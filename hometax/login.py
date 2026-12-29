"""홈택스 아이디 로그인(공통 로그인 금고 연동).

권장 등록 방법:
  「홈택스 신고」 창의 「홈택스 로그인 설정」 또는 `py -m jhvault card hometax`

사용법:
  py -m hometax.login login                                          # 전용 Chrome에서 로그인(인증서 창 포함)
  py -m hometax.login sign                                           # 떠 있는 인증서 창에 서명
  py -m hometax.login save "D:\\...\\(홈택스)아이디, 비밀번호.txt"   # (구형 호환) txt 파일에서 금고로 저장
"""
from __future__ import annotations

from contextlib import nullcontext
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import submit_guard
from submit_guard import playwright_lock

from . import credentials, popups, runlog
from .browser import MAIN_URL, hometax_page

FRAME = "#mf_txppWframe_"  # 2026-10-19 로그인 상자 ID 앞부분(10-21 이후 loginboxFrame_ 아래로 바뀜, _open_id_login 참고)

_AUTH_REJECTED_PATTERNS: tuple[str, ...] = (
    "비밀번호가 틀",
    "비밀번호가 일치하지",
    "비밀번호 오류",
    "비밀번호가 잘못",
    "비밀번호를 잘못",
    "비밀번호가 올바르지",
    "비밀번호가 맞지",
    "암호가 틀",
    "암호가 일치하지",
    "암호 오류",
    "암호가 잘못",
    "암호를 잘못",
    "인증서 로그인에 실패",
    "아이디 또는 비밀번호",
    "아이디/비밀번호가 일치하지",
    "로그인에 실패",
)


def _is_auth_rejected_message(text: str) -> bool:
    """비밀번호·인증서 암호 거절의 명확한 안내 문구인지 판정한다.

    시간 초과·화면 변경·단순 안내(예: 비밀번호 변경 안내)에는 반응하지 않는다.
    """
    if not text:
        return False
    normalized = " ".join(str(text).split())
    return any(pattern in normalized for pattern in _AUTH_REJECTED_PATTERNS)


def _unpack_credentials(loaded: Any) -> credentials.HometaxCredentials:
    if isinstance(loaded, credentials.HometaxCredentials):
        return loaded
    user_id, password = loaded
    return credentials.HometaxCredentials(
        user_id=user_id,
        password=password,
        cert_password=password,
        cert_source="hometax",
        source="legacy",
        vault=None,
    )


HEADER_STABLE = 1.5  # 머리글 상태가 이만큼 계속 같아야 판정한다(초)


def _header_now(page) -> str:
    if page.get_by_text("로그아웃", exact=True).filter(visible=True).count():
        return "in"
    if _cert_password(page) is not None:
        return "cert"
    if page.get_by_text("로그인", exact=True).filter(visible=True).count():
        return "out"
    return ""


def wait_header(page, timeout: float | None = None) -> str:
    """머리글이 그려져 HEADER_STABLE초 동안 같은 상태일 때 돌려준다: "in"(「로그아웃」)·"out"(「로그인」)·"cert"(인증서 창)·"unknown".

    2026-12-19: 이미 로그인된 전용 Chrome에서 domcontentloaded 직후 머리글이 그려지기 전에 판정해 「로그인 안 됨」으로
    보고, 로그인 상태 화면에서 머리글 「로그인」을 60초 기다리다 멈췄다(기록 20261219-203604-login, 머리글은 「로그아웃」).
    같은 날 헤드리스 실측(로그아웃 상태 새 창): 6.7초쯤 머리글이 처음 그려질 때 0.1초 동안 「로그아웃」이 보였다가
    주소가 menuCd=index3로 바뀌며 「로그인」으로 바뀐다. 그래서 처음 보인 글자로 판정하지 않고 잠시 계속 같은지 본다."""
    deadline = time.monotonic() + (HEADER_WAIT if timeout is None else timeout)
    seen, since = "", time.monotonic()
    while True:
        now = _header_now(page)
        if now != seen:
            seen, since = now, time.monotonic()
        elif now and time.monotonic() - since >= HEADER_STABLE:
            return now
        if time.monotonic() >= deadline:
            return seen or "unknown"
        page.wait_for_timeout(250)


def is_logged_in(page) -> bool:
    return page.locator("#mf_wfHeader_group1503").filter(has_text="로그아웃").count() > 0 or \
        page.get_by_text("로그아웃", exact=True).first.is_visible()


def on_login_page(page) -> bool:
    """전체 로그인 화면(「아이디 로그인」 탭 버튼)이 보이는지. 같은 문구의 숨은 제목은 버튼 역할로 거른다."""
    return page.get_by_role("button", name="아이디 로그인", exact=True).is_visible()


def _cert_password(page):
    """MagicLine 인증서 선택창(dscert 프레임)의 비밀번호 칸. 창이 떠 있지 않으면 None."""
    frame = page.frame(name="dscert")
    if frame is None:
        return None
    field = frame.locator("#input_cert_pw")
    return field if field.count() and field.is_visible() else None


def _cert_alert(page) -> str:
    """인증서 선택창 안에 그려진 알림 문구(없으면 ""). 브라우저 알림이 아니라 dialog 이벤트로 오지 않는다."""
    frame = page.frame(name="dscert")
    if frame is None:
        return ""
    alert = frame.locator("#alert_msg").filter(visible=True)
    return " ".join(alert.first.inner_text().split()) if alert.count() else ""


def _sign(page, password: Any, *, source_service: str = "hometax", vault: Any = None,
          purpose: str = "login") -> None:
    """인증서 목록에서 선택된 인증서(홈택스가 기본 선택)로 서명한다.

    purpose="submit"(로그인 뒤 뜬 서명창, 곧 제출 전자서명)은 사용자 확인 블록 안에서만 한다(2026-12-18)."""
    if purpose != "login":
        submit_guard.check_signature()
    field = _cert_password(page)
    if field is None:
        raise RuntimeError("인증서 선택창이 떠 있지 않습니다.")
    # 2026-11-07 실측: 창 안에 「인증서 로그인에 실패하였습니다」가 떠 있는데도 비밀번호 칸이 보여 세 번 넣었다.
    # 비밀번호가 틀린 경우라면 인증서가 잠길 수 있으므로 창 안에 알림이 보이면 더 넣지 않는다.
    alert = _cert_alert(page)
    if alert:
        safe_alert = credentials.mask_text(alert)
        message = (
            f"인증서 창에 「{safe_alert[:80]}」 알림이 떠 있어 비밀번호를 더 넣지 않습니다. "
            "Chrome 화면을 확인하세요."
        )
        if _is_auth_rejected_message(safe_alert):
            credentials.report_login(source_service, ok=False, reason="auth_rejected", vault=vault)
            raise credentials.AuthRejectedError(source_service, message)
        raise RuntimeError(message)
    # MagicLine은 키 입력 이벤트로 값을 받으므로 fill 대신 한 글자씩 실제 키를 보낸다.
    field.click()
    credentials.use_secret(password, lambda pw: field.press_sequentially(pw, delay=40))
    page.frame(name="dscert").locator("#btn_confirm_iframe").click()


class IdFormNotOpened(RuntimeError):
    """「아이디 로그인」 탭은 눌리는데 아이디 칸이 열리지 않았다. 아이디·비밀번호는 아직 넣지 않은 상태다."""


def _open_id_login(page, user_id: str, password: Any, *, tries: int | None = None) -> None:
    """머리글 「로그인」 → 「아이디 로그인」 탭 → 아이디·비밀번호 → 「로그인」.

    2026-10-21 홈택스가 로그인 상자 요소 ID를 `mf_txppWframe_loginboxFrame_…`로 바꿔 종전 ID(anchor15·iptUserId·
    iptUserPw·anchor25)가 사라졌다. ID 끝부분과 보이는 글자로 찾아 다음 변경에도 버티게 한다."""
    # 2026-10-23: 전체 로그인 화면에서는 머리글을 다시 누르지 않는다.
    # 같은 문구의 숨은 제목이 있어 실제 버튼 역할로 구별한다.
    tab = page.get_by_role("button", name="아이디 로그인", exact=True)
    if not on_login_page(page):
        _open_login_screen(page)
    _show_id_form(page, tab, tries)
    page.locator("input[id$='_iptUserId']:visible").first.fill(user_id)
    pw_field = page.locator("input[id$='_iptUserPw']:visible").first
    credentials.use_secret(password, lambda pw: pw_field.fill(pw))
    submit = page.get_by_role("button", name="로그인", exact=True).filter(visible=True)
    if submit.count() != 1:
        raise RuntimeError("아이디 로그인 버튼을 한 개로 확인하지 못했습니다.")
    # 로그인 뒤 메인 화면의 장시간 연결 때문에 클릭 자체가 시간 초과여도
    # 로그인은 성공한 경우가 있었다. 완료는 아래 상태 폴링으로 판단한다.
    submit.click(no_wait_after=True)


HEADER_WAIT = 30.0  # 머리글 「로그인」을 기다리는 초(한 번 새로 연 뒤에도 같은 만큼)


class LoginScreenNotFound(RuntimeError):
    """첫 화면을 새로 열어도 머리글 「로그인」이 보이지 않았다. 아이디·비밀번호는 넣지 않았다."""


def _open_login_screen(page) -> None:
    """머리글 「로그인」을 누른다. HEADER_WAIT초 안에 안 보이면 첫 화면을 한 번 새로 열고 다시 기다린다.

    2026-12-19 헤드리스 Chrome 실측(로그인 정보 없이): 새 창에서 첫 화면을 열면 5초까지 빈 화면이고 7초쯤
    `menuCd=index3`로 바뀌며 머리글 `#mf_wfHeader_group1503`(「로그인」)이 보인다. 전체 로그인 화면은 주소가 바뀌지
    않고 머리글을 눌러야만 뜬다(「아이디 로그인」 `a[role=button]#mf_txppWframe_anchor15`). 세목 메뉴 주소를
    로그아웃 상태로 열면 로그인 화면이 아니라 메뉴 화면이 뜨므로(같은 실측) 그 주소로 우회하지 않는다.
    Chrome 재시작 직후 머리글을 못 찾으면 잠금이 원인을 「제출 단추일 수 있음」으로 가렸다(playwright_lock.TargetNotFound)."""
    for attempt in range(2):
        header = page.get_by_text("로그인", exact=True).filter(visible=True).first
        try:
            header.click(no_wait_after=True, timeout=HEADER_WAIT * 1000)
            return
        except playwright_lock.TargetNotFound:
            if attempt:
                break
            print(f"STEP 로그인: 머리글 「로그인」이 {HEADER_WAIT:.0f}초 안에 보이지 않아 첫 화면을 새로 엽니다", flush=True)
            page.goto(MAIN_URL, wait_until="domcontentloaded")
    raise LoginScreenNotFound(
        f"첫 화면을 새로 열어도 머리글 「로그인」이 {HEADER_WAIT:.0f}초 안에 보이지 않습니다. "
        "아이디·비밀번호는 넣지 않았습니다. 전용 Chrome 화면(안내 창·빈 화면·인터넷)을 확인하세요.")


TAB_TRIES, TAB_WAIT = 6, 3.0  # 「아이디 로그인」 탭을 누르는 횟수와 한 번에 아이디 칸을 기다리는 초
REOPEN_TRIES = 10  # 화면을 새로 연 뒤에 탭을 누르는 횟수(한 번만 새로 연다)
SETTLE_QUIET, SETTLE_MAX = 1.0, 10.0  # 새로 연 첫 화면에서 받는 파일이 없어야 하는 초와 최대로 기다리는 초


def _show_id_form(page, tab, tries: int | None = None) -> None:
    """탭을 누르고 아이디 칸이 보일 때까지 기다린다. 안 보이면 다시 누른다.

    Chrome을 새로 띄운 직후에는 홈택스 스크립트가 버튼에 붙기 전이라 클릭이 무시되고 「공동·금융 인증」 탭이
    그대로 남는다(2026-10-30 실측). 한 번 누르고 아이디 칸을 30초 기다리던 때는 그대로 멈췄다.
    탭 동작은 보안 스크립트(sesw.hometax.go.kr/secs/veraportNX)까지 다 받은 뒤에야 붙는다(화면 소스로 확인).
    2026-12-17 새 PC 첫 실행에서는 18초 동안 여섯 번 눌러도 동작이 붙지 않았다(그 응답 지연으로 추정).
    이때는 _enter_id_login이 화면을 새로 연다."""
    field = page.locator("input[id$='_iptUserId']:visible")
    for _ in range(tries or TAB_TRIES):
        tab.click()
        deadline = time.monotonic() + TAB_WAIT
        while time.monotonic() < deadline:
            if field.count():
                return
            page.wait_for_timeout(250)
    raise IdFormNotOpened("「아이디 로그인」 탭을 눌러도 아이디 로그인 칸이 열리지 않습니다. 전용 Chrome 화면을 확인하세요.")


def _watch_requests(page) -> set:
    """지금부터 보낸 스크립트·자료 요청 중 아직 끝나지 않은 것을 담는 집합. 왜 준비가 안 됐는지 기록에 남기는 데 쓴다."""
    waiting: set = set()

    def started(request) -> None:
        if request.resource_type in ("script", "xhr", "fetch"):
            waiting.add(request)

    page.on("request", started)
    page.on("requestfinished", waiting.discard)
    page.on("requestfailed", waiting.discard)
    return waiting


def _waiting_text(waiting: set) -> str:
    """응답을 기다리는 파일의 주소(물음표 뒤 값은 뺀다). 최대 3개."""
    urls = [urllib.parse.urlsplit(request.url) for request in list(waiting)]
    names = sorted({f"{u.netloc}{u.path}" for u in urls})
    return credentials.mask_text(", ".join(names[:3])) if names else "없음"


def _wait_settled(page, waiting: set) -> None:
    """첫 화면이 받는 파일이 SETTLE_QUIET초 동안 없을 때까지 기다린다(최대 SETTLE_MAX초).

    첫 화면의 작은 로그인 상자가 스크립트를 받는 중에 「로그인」을 누르면 상자가 사라지면서 홈택스 스크립트가 오류로
    끝나고, 같은 스크립트를 기다리던 로그인 화면의 탭에 동작이 붙지 않는다(2026-12-17 저장된 화면 소스로 재현)."""
    deadline = time.monotonic() + SETTLE_MAX
    quiet_since = time.monotonic()
    while time.monotonic() < deadline:
        if waiting:
            quiet_since = time.monotonic()
        elif time.monotonic() - quiet_since >= SETTLE_QUIET:
            return
        page.wait_for_timeout(250)


def _stop_if_unexpected(page, windows: list) -> None:
    """처음 보는 알림이나 새 창이 떠 있으면 누르거나 닫지 않고 멈춘다(화면을 새로 열면 안내가 사라지므로 먼저 본다)."""
    messages = popups.visible_messages(page)
    if messages:
        raise RuntimeError(_notice_message(messages))
    if any(not window.is_closed() for window in windows):
        raise RuntimeError("로그인 중 새 창이 떠서 멈췄습니다. 전용 Chrome에서 새 창의 안내를 확인하세요.")


def _enter_id_login(page, user_id: str, password: Any) -> None:
    """아이디 로그인. 아이디 칸이 안 열리면 홈택스 첫 화면을 새로 열어 한 번만 더 한다.

    새로 여는 것은 아이디·비밀번호를 넣기 전(IdFormNotOpened)뿐이라 로그인 시도 횟수는 늘지 않는다."""
    windows: list = []  # 이 화면이 새로 띄운 창
    page.on("popup", windows.append)
    waiting = _watch_requests(page)
    try:
        _open_id_login(page, user_id, password)
        return
    except IdFormNotOpened:
        _stop_if_unexpected(page, windows)
        print(f"STEP 로그인: 로그인 화면이 준비되지 않아 새로 엽니다(응답 대기: {_waiting_text(waiting)})", flush=True)
    page.goto(MAIN_URL, wait_until="domcontentloaded")
    _wait_settled(page, waiting)
    try:
        _open_id_login(page, user_id, password, tries=REOPEN_TRIES)
    except IdFormNotOpened as exc:
        _stop_if_unexpected(page, windows)
        raise IdFormNotOpened(
            "화면을 새로 열어도 아이디 로그인 칸이 열리지 않습니다. 아이디·비밀번호는 넣지 않았습니다. "
            f"응답을 기다리는 파일: {_waiting_text(waiting)}. 전용 Chrome 화면과 인터넷·보안프로그램을 확인하세요."
        ) from exc


NOTICE_GRACE = 3.0  # 규칙에 없는 알림이 이만큼 계속 떠 있으면 기다리지 않고 멈춘다(초)


def _unknown_notices(page) -> list[str]:
    return [m for m in popups.visible_messages(page) if not any(key in m for key, _ in popups.RULES)]


def _wait_logged_in_or_cert(page, timeout: float = 20.0, notices: list[str] | None = None) -> str:
    """로그인 완료("in")·인증서 창("cert")·규칙에 없는 알림("notice")·시간 초과("unknown").

    2026-10-27 로그인 직후 메뉴로 넘어가지 않고 멈춘 실행이 있었다. 규칙에 없는 알림이 떠 있으면
    시간 초과까지 기다리지 않고 그 문구를 notices에 담아 돌려준다(누르지 않는다)."""
    deadline = time.monotonic() + timeout
    seen_since = None
    while time.monotonic() < deadline:
        # 같은 문구의 숨은 요소가 앞에 있어도 보이는 「로그아웃」이 하나라도 있으면 로그인으로 본다.
        if page.get_by_text("로그아웃", exact=True).filter(visible=True).count() > 0:
            return "in"
        if _cert_password(page) is not None:
            return "cert"
        # 인증 직후 「세무대리인 전용 화면」 알림이 떠야 로그아웃 메뉴가 보인다.
        popups.handle(page, rounds=1, wait=0)
        unknown = _unknown_notices(page)
        if not unknown:
            seen_since = None
        elif seen_since is None:
            seen_since = time.monotonic()
        elif time.monotonic() - seen_since >= NOTICE_GRACE:
            if notices is not None:
                notices[:] = unknown
            return "notice"
        time.sleep(0.5)
    return "unknown"


def _notice_message(notices: list[str]) -> str:
    text = credentials.mask_text(" / ".join(" ".join(m.split()) for m in notices))[:120]
    return f"로그인 중 처리 규칙에 없는 화면 알림이 떠서 멈췄습니다: 「{text}」 Chrome에서 알림을 확인하세요."


def _handle_dialog_rejection(alerts: list[str], *, target: str, vault: Any, phase_message: str) -> str:
    if any(_is_auth_rejected_message(msg) for msg in alerts):
        credentials.report_login(target, ok=False, reason="auth_rejected", vault=vault)
        raise credentials.AuthRejectedError(target, phase_message)
    return phase_message


def _handle_notice_rejection(notices: list[str], *, target: str, vault: Any) -> str:
    msg = _notice_message(notices)
    if any(_is_auth_rejected_message(n) for n in notices):
        credentials.report_login(target, ok=False, reason="auth_rejected", vault=vault)
        raise credentials.AuthRejectedError(target, msg)
    return msg


def login(*, vault: Any = None, lookup_page=None) -> str:
    """아이디 로그인 뒤 이어지는 인증서 창까지 금고 우선순위(hometax.cert_password → cert → hometax.password)로 처리한다."""
    if lookup_page is not None:
        url = urllib.parse.urlsplit(lookup_page.url)
        if url.scheme != "https" or url.netloc not in {"www.hometax.go.kr", "hometax.go.kr"}:
            raise RuntimeError("홈택스 조회 창을 확인하지 못했습니다.")
        loaded = credentials.load(vault=vault, vault_only=True)
    else:
        loaded = credentials.load(vault=vault) if vault is not None else credentials.load()
    creds = _unpack_credentials(loaded)
    print("STEP 로그인: 전용 Chrome 연결", flush=True)
    with (hometax_page() if lookup_page is None else nullcontext(lookup_page)) as page:
        page.wait_for_load_state("domcontentloaded")
        header = wait_header(page)  # 머리글이 그려지기 전에 판정하지 않는다(2026-12-19)
        if header == "in" or is_logged_in(page):
            return "이미 로그인되어 있습니다."
        if header != "cert" and _cert_password(page) is None:
            print("STEP 로그인: 아이디 로그인", flush=True)
            try:
                if lookup_page is None:
                    _enter_id_login(page, creds.user_id, creds.password)
                else:
                    _open_id_login(page, creds.user_id, creds.password)
            except Exception:
                if lookup_page is None:
                    runlog.snapshot(page, "login")
                raise
        # 아이디 로그인 뒤 인증서 창이 두 번 이어서 뜬다(2026-10-19 실측). 비밀번호가 틀리면
        # 인증서가 잠길 수 있어 오류 알림이 보이면 더 넣지 않고 금고에 auth_rejected를 보고한다.
        alerts: list[str] = []

        def on_dialog(dialog) -> None:
            raw_msg = getattr(dialog, "message", "")
            if callable(raw_msg):
                raw_msg = raw_msg()
            alerts.append(credentials.mask_text(str(raw_msg or "")))
            dialog.dismiss()

        page.on("dialog", on_dialog)
        notices: list[str] = []
        signed_any = False
        for attempt in range(3):
            state = _wait_logged_in_or_cert(page, notices=notices)
            if alerts:
                target = creds.cert_source if signed_any else "hometax"
                return _handle_dialog_rejection(
                    alerts,
                    target=target,
                    vault=creds.vault,
                    phase_message="로그인 중 확인되지 않은 알림이 떠서 멈췄습니다. Chrome 안내를 확인하세요. 자동 재시도하지 않습니다.",
                )
            if state == "notice":
                target = creds.cert_source if signed_any else "hometax"
                return _handle_notice_rejection(notices, target=target, vault=creds.vault)
            if state != "cert":
                break
            print(f"STEP 로그인: 인증서 서명 {attempt + 1}", flush=True)
            _sign(page, creds.cert_password, source_service=creds.cert_source, vault=creds.vault)
            signed_any = True
            _wait_cert_closed(page)
            post_alert = _cert_alert(page)
            if post_alert:
                safe_alert = credentials.mask_text(post_alert)
                msg = (
                    f"인증서 창에 「{safe_alert[:80]}」 알림이 떠 있어 비밀번호를 더 넣지 않습니다. "
                    "Chrome 화면을 확인하세요."
                )
                if _is_auth_rejected_message(safe_alert):
                    credentials.report_login(
                        creds.cert_source, ok=False, reason="auth_rejected", vault=creds.vault
                    )
                    raise credentials.AuthRejectedError(creds.cert_source, msg)
                return msg
            if alerts:
                return _handle_dialog_rejection(
                    alerts,
                    target=creds.cert_source,
                    vault=creds.vault,
                    phase_message="인증 중 알림이 떠서 멈췄습니다. Chrome 안내를 확인하세요. 비밀번호를 재시도하지 않습니다.",
                )
        print("STEP 로그인: 완료 확인", flush=True)
        state = _wait_logged_in_or_cert(page, notices=notices)
        if alerts:
            target = creds.cert_source if signed_any else "hometax"
            return _handle_dialog_rejection(
                alerts,
                target=target,
                vault=creds.vault,
                phase_message="로그인 중 확인되지 않은 알림이 떠서 멈췄습니다. Chrome 안내를 확인하세요. 자동 재시도하지 않습니다.",
            )
        if state == "notice":
            target = creds.cert_source if signed_any else "hometax"
            return _handle_notice_rejection(notices, target=target, vault=creds.vault)
        if state != "in":
            return "로그인 완료를 확인하지 못했습니다. 전용 Chrome 창의 안내(추가 인증·팝업)를 확인하세요."
        popups.handle(page)  # 세무대리인 전용 화면 → 확인, 화면축소 → 취소
        credentials.report_login("hometax", ok=True, vault=creds.vault)
        if signed_any and creds.cert_source not in ("hometax", "legacy"):
            credentials.report_login(creds.cert_source, ok=True, vault=creds.vault)
        if lookup_page is not None:
            page.remove_listener("dialog", on_dialog)
        return "로그인했습니다."


def _wait_cert_closed(page, timeout: float = 10.0) -> None:
    """확인을 누른 인증서 창이 닫히거나 칸이 비워질 때까지 기다린다(같은 창에 두 번 넣지 않게)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        field = _cert_password(page)
        if field is None or not field.input_value():
            time.sleep(1.0)
            return
        time.sleep(0.3)


def sign(*, vault: Any = None) -> str:
    """지금 떠 있는 인증서 선택창(제출 전자서명 등)에 저장된 비밀번호를 넣고 확인을 누른다."""
    loaded = credentials.load(vault=vault) if vault is not None else credentials.load()
    creds = _unpack_credentials(loaded)
    with hometax_page() as page:
        if not is_logged_in(page):  # 로그인 화면의 인증서 창
            _sign(page, creds.cert_password, source_service=creds.cert_source, vault=creds.vault)
            return "인증서 서명 확인을 눌렀습니다."
        # 로그인된 뒤 뜬 서명창은 제출 전자서명이다. 사용자가 확인 창에서 「예」를 누를 때만 서명한다(2026-12-18).
        with submit_guard.user_approved("홈택스 로그인 뒤 뜬 인증서 창(제출 전자서명)에 저장된 비밀번호로 서명"):
            _sign(page, creds.cert_password, source_service=creds.cert_source, vault=creds.vault, purpose="submit")
        return "인증서 서명 확인을 눌렀습니다."


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(argv) >= 2 and argv[0] == "save":
        try:
            masked = credentials.save_from_file(Path(argv[1]))
            print(f"저장했습니다: 아이디 {masked} (공통 로그인 금고 우선 저장·호환 사본 연동)")
            print("안내: 평문 txt 파일 방식은 구형 호환용입니다. 앞으로는 「홈택스 로그인 설정」 카드 창을 사용하세요.")
            return credentials.EXIT_OK
        except Exception as exc:
            print(f"ERROR {credentials.mask_text(str(exc))}")
            return credentials.EXIT_ERROR
    if argv[:1] == ["login"]:
        with runlog.recording("login"):
            try:
                print(login())
                return credentials.EXIT_OK
            except credentials.NeedLoginError as exc:
                print(f"NEED_LOGIN {exc.item_ref}")
                print(f"ERROR {credentials.mask_text(str(exc))}")
                return credentials.EXIT_NEED_LOGIN
            except (credentials.AuthBlockedCredentialError, credentials.AuthRejectedError) as exc:
                print(f"AUTH_BLOCKED {exc.item_ref}")
                print(f"ERROR {credentials.mask_text(str(exc))}")
                return credentials.EXIT_AUTH_BLOCKED
            except Exception as exc:
                runlog.exception()
                print(f"ERROR {credentials.mask_text(str(exc))}")
                return credentials.EXIT_ERROR
    if argv[:1] == ["sign"]:
        try:
            print(sign())
            return credentials.EXIT_OK
        except credentials.NeedLoginError as exc:
            print(f"NEED_LOGIN {exc.item_ref}")
            print(f"ERROR {credentials.mask_text(str(exc))}")
            return credentials.EXIT_NEED_LOGIN
        except (credentials.AuthBlockedCredentialError, credentials.AuthRejectedError) as exc:
            print(f"AUTH_BLOCKED {exc.item_ref}")
            print(f"ERROR {credentials.mask_text(str(exc))}")
            return credentials.EXIT_AUTH_BLOCKED
        except Exception as exc:
            print(f"ERROR {credentials.mask_text(str(exc))}")
            return credentials.EXIT_ERROR
    print(__doc__)
    return 2


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("hometax.login", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
