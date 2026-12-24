"""홈택스 파일변환신고(양도소득세·증여세·상속세): 검증 → (사용자 승인) → 제출 → 접수증·납부서 PDF.

2026-10-19 증여세 첫 실제 신고 건으로 확인한 화면 흐름을 옮겼다. 세 세목 모두 「신고/납부 > 세금신고 >
세목」 첫 화면에 같은 「파일변환신고」 카드가 있다(로그아웃 상태로 확인). 카드 다음 화면은 증여세만
실제로 확인했다. 양도소득세는 카드 뒤에 예정·확정 선택이 나오면 신고 파일의 신고구분코드(03 예정,
01 확정)대로 고른다.

  py -m hometax.conversion login <세목>                      # 로그인 후 그 세목의 파일변환신고 화면 열기
  py -m hometax.conversion run <세목> <신고파일> [저장폴더] [--auto-submit]  # 로그인부터 접수증·파일명 변경까지(화면 버튼)
  py -m hometax.conversion prepare <세목> <신고파일>         # 로그인부터 검증·제출 목록까지
  py -m hometax.conversion validate <세목> <신고파일>        # 올리고 검증, 제출 목록 요약을 보여 주고 멈춘다
  py -m hometax.conversion submit <신고파일> <저장폴더>      # 프로그램이 「전자파일 제출하기」를 누른다(명시적 선택)
  py -m hometax.conversion receipt <접수번호> <저장폴더>     # 이미 접수된 건의 접수증(·납부서)만 다시 받기
  py -m hometax.conversion release <신고파일>               # 「제출 여부 확인 필요」 풀기(홈택스에서 미접수를 확인한 뒤에만)

세목은 양도소득세·증여세·상속세(또는 transfer·gift·inheritance).
run은 기본으로 제출 목록에서 멈추고, 사용자가 Chrome에서 「전자파일 제출하기」와 확인 창을 직접 누르기를
기다린다. 접수 완료 화면이 보이면 접수증·납부서를 받고 이름을 바꾼다(2026-12-11 사용자 결정: 올리기·검증·첨부는
자동, 「제출」은 사용자가 직접). `--auto-submit`을 주면 예전처럼 프로그램이 누른다(결정 0011, 2026-10-19).
세액이 있으면 납부서도 받는다(납부서 저장 실패는 접수에 영향 없이 사유만 알린다).
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import submit_guard
from submit_guard import certificate

from . import checkpoint, credentials, login as login_module, popups, received, runlog
from .amounts import file_amounts, installment
from .batch import late_filing_reason
from .browser import MAIN_URL, hometax_page
from .login import login
from .receipt_name import rename_hint, rename_outputs

MENU_URL = ("https://hometax.go.kr/websquare/websquare.html?w2xPath=/ui/pp/index_pp.xml"
            "&tmIdx=04&tm2lIdx=0405000000&tm3lIdx={code}")
# 세목 → (홈택스 「세금신고」 메뉴 코드, 신고 파일 01 레코드 서식코드 앞부분). 메뉴 코드는 2026-10-19
# 홈택스 메뉴 a_0405xx0000에서 읽었다. 상속세 서식코드 G1010(G101000)은 hometax.batch.FORMS·amounts와 같다
# (2026-10-27 실제 상속세 파일의 서식코드, 2026-12-23부터 대조).
TAXES = {
    "양도소득세": ("0405050000", "C1163"),
    "증여세": ("0405060000", "G1015"),
    "상속세": ("0405150000", "G1010"),
}
ALIASES = {"transfer": "양도소득세", "gift": "증여세", "inheritance": "상속세"}


def tax_name(value: str) -> str:
    name = ALIASES.get(value, value)
    if name not in TAXES:
        raise ValueError(f"세목은 {', '.join(TAXES)} 중 하나입니다: {value}")
    return name


def check_file(tax: str, filing: Path) -> None:
    """신고 파일의 서식코드가 고른 세목과 다르면 올리기 전에 멈춘다."""
    if filing.suffix.lower() != ".01":
        raise RuntimeError(late_filing_reason(filing)
                           or "홈택스 신고 파일(.01)을 선택하세요. 위택스 Y13 파일은 홈택스로 보내지 않습니다.")
    prefix = TAXES[tax][1]
    form = filing.read_bytes()[2:9].decode("ascii", "replace")
    if prefix and not form.startswith(prefix):
        raise RuntimeError(f"{filing.name}은 {tax} 신고 파일이 아닙니다(서식코드 {form}).")
    if late := late_filing_reason(filing):  # 이름만 .01인 기한후신고 파일
        raise RuntimeError(late)


def transfer_kind(filing: Path) -> str:
    """양도소득세 신고 파일 01 레코드의 신고구분코드(27~28바이트): 03 예정, 01 확정."""
    code = filing.read_bytes()[26:28].decode("ascii", "replace")
    return {"03": "예정신고", "01": "확정신고"}.get(code, "")
_CONFIRM = "input[id$='_wframe_btn_confirm']:visible"


@dataclass
class Pending:
    name: str
    period: str
    form: str
    status: str
    tax_base: int
    payable: int
    computed_tax: int | None = None  # 산출세액(신고 파일 03 레코드에서 읽음, 못 읽으면 None)
    surcharge: int = 0  # 세대생략가산액
    note: str = ""
    kind: str = ""  # 신고구분(예: 예정(중간예납))
    filing_type: str = ""  # 신고유형(예: 정기신고·수정신고·기한후신고)
    listed: int = 1  # 제출 목록의 전체 건수(「총 N건」). 다음 쪽에 있거나 읽지 못한 줄도 센다. 건수를 못 읽으면 0
    # 목록에 보이는 주민등록번호 앞 6자리. 파일과 견주기만 하고 출력·저장하지 않는다(_public, checkpoint.key)
    id_front: str = field(default="", repr=False)


def _public(row: Pending) -> dict:
    """RESULT로 내보낼 칸(주민등록번호 앞자리는 뺀다)."""
    return {name: value for name, value in asdict(row).items() if name != "id_front"}


def _confirm(page, expected: str, timeout: float = 15.0) -> None:
    """expected 문구가 든 알림의 확인을 누른다. 다른 알림이면 멈춘다."""
    # 확인을 누른 앞 알림이 잠깐 남아 있어 바로 다음 알림으로 착각하지 않도록, 기대한 알림이
    # 뜰 때까지 기다리고 누른 뒤에는 그 알림이 사라질 때까지 기다린다(2026-10-19 실측).
    deadline = time.monotonic() + timeout
    messages: list[str] = []
    while time.monotonic() < deadline:
        messages = popups.visible_messages(page)
        if any(expected in m for m in messages):
            submit_guard.check("확인", expected)  # 제출을 묻는 알림이면 사용자 확인 블록 안에서만 누른다
            box = page.locator(popups._BOX).filter(has_text=expected).last  # 겹치면 위(나중) 알림부터
            box.locator("input[id$='_wframe_btn_confirm']").first.click()
            box.wait_for(state="hidden", timeout=10000)
            return
        time.sleep(0.25)
    raise TimeoutError(f"알림이 뜨지 않았습니다: {expected}" + (f" (떠 있는 알림: {messages})" if messages else ""))


def _visible(page, text: str) -> bool:
    return page.get_by_text(text, exact=False).filter(visible=True).count() > 0


def _wait_gone(page, text: str, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _visible(page, text):
            return
        time.sleep(0.5)
    raise TimeoutError(f"'{text}' 화면이 끝나지 않았습니다.")


def _wait_until(check, timeout: float, what: str, step: float = 0.5) -> None:
    """check()가 참이 될 때까지 기다린다. 고정 대기 대신 조건이 맞는 즉시 다음으로 간다."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(step)
    raise TimeoutError(f"{what} 화면을 기다리다 멈췄습니다({timeout:.0f}초).")


def _settled_count(locator, what: str, timeout: float = 30.0, quiet: int = 2, step: float = 0.5) -> int:
    """줄이 하나 이상 그려지고 quiet번 연달아 같은 수일 때의 줄 수. 줄이 끝내 없으면 TimeoutError."""
    deadline = time.monotonic() + timeout
    last, same = -1, 0
    while time.monotonic() < deadline:
        count = locator.count()
        same = same + 1 if count == last else 0
        last = count
        if count and same >= quiet:
            return count
        time.sleep(step)
    raise TimeoutError(f"{what} 화면을 기다리다 멈췄습니다({timeout:.0f}초).")


def _file_frame(page):
    """RAON K 업로더의 파일 입력이 든 프레임. 화면 전환 중 사라진 프레임은 건너뛴다."""
    for frame in page.frames:
        try:
            if not frame.is_detached() and frame.locator("input[type=file]").count():
                return frame
        except Exception:
            continue
    return None


class SessionExpired(RuntimeError):
    """머리글은 로그인 상태였는데 메뉴를 열자 홈택스가 로그인 화면을 냈다(서버 쪽 세션 만료)."""


def _raise_if_login_page(page) -> None:
    # 2026-11-05 실측: 오래 둔 창은 머리글에 「로그아웃」이 남아 「이미 로그인」으로 보았지만, 메뉴를 열자
    # 로그인 화면이 떠 파일변환신고를 30초 기다리다 멈췄다. 로그인 화면이면 바로 알려 다시 로그인하게 한다.
    if login_module.on_login_page(page):
        raise SessionExpired("홈택스 로그인이 끊겨 있습니다.")


def _open_menu(page, tax: str) -> None:
    """세목 메뉴(신고서 제출 화면)를 연다. 로그인 끊김이면 SessionExpired."""
    page.goto(MENU_URL.format(code=TAXES[tax][0]))
    popups.handle(page)
    _raise_if_login_page(page)


def _open_conversion(page, tax: str, filing: Path | None = None) -> None:
    _open_menu(page, tax)
    page.get_by_text("파일변환신고", exact=True).filter(visible=True).first.click()
    chose = False
    for _ in range(60):
        if _file_frame(page) is not None:
            return
        _raise_if_login_page(page)
        if tax == "양도소득세" and not chose and filing is not None:
            kind = transfer_kind(filing)
            option = page.get_by_text(kind, exact=False).filter(visible=True) if kind else None
            if option is not None and option.count() and option.first.is_visible():
                option.first.click()
                chose = True
        time.sleep(0.5)
    raise TimeoutError(f"{tax} 파일변환신고 화면이 열리지 않았습니다. 홈택스 화면을 확인하세요.")


def _frame_text(frame) -> str:
    try:
        return frame.locator("body").inner_text() if frame is not None else ""
    except Exception:
        return ""


BUSY_NOTICE = "형식검증이 진행중입니다"  # 검증이 돌고 있을 때 파일검증하기를 다시 누르면 뜬다(2026-10-21 실측)
PROGRESS_TEXTS = ("검증 중입니다", "가 진행중입니다")  # 진행 모달 「변환파일 검증 중입니다」, 상태 줄 「[형식검증하기]가 진행중입니다」
DONE_TEXT = "내용검증하기]가 완료"
# 「제출하러 가기」 뒤 확인 창: [확인]은 경고 목록, [취소]는 그대로 제출로 이어진다고 적혀 있다. 어느 쪽도 누르지 않고
# 멈춰 사람이 경고를 보게 한다(2026-10-27 양도소득세 부동산 예정신고 실측).
CONTENT_WARNING_TEXT = "확인이 필요한 (경고/안내) 메시지가 있습니다"
FORMAT_FAIL_TEXT = "내용검증이 가능한 자료가 존재하지 않습니다"  # 형식검증 오류 뒤(2026-10-27 실측)
RERUN_NOTICE = "이미 검증이 완료된 자료"  # 같은 화면에 이전 검증 결과가 있으면 다시 할지 묻는다


def _all_text(page) -> str:
    """본문과 모든 프레임의 글자(진행 모달이 프레임 안에 있어도 보이게)."""
    parts = []
    for frame in page.frames:
        try:
            if not frame.is_detached():
                parts.append(frame.locator("body").inner_text())
        except Exception:
            continue
    return "\n".join(parts)


def _confirm_notice(page, text: str) -> bool:
    """text가 든 알림이 보이면 확인을 누르고 참. WebSquare 알림이 아니어도 보이는 「확인」을 누른다."""
    if any(text in m for m in popups.visible_messages(page)):
        # 같은 알림이 겹쳐 뜨면 위(나중) 알림이 아래 알림의 확인을 가려 .first 클릭이 30초 막힌다(2026-10-23 실측).
        # 누르는 순간 알림이 다시 그려져 요소가 바뀌면 30초 기본 대기에 걸린다(2026-10-23 실측).
        # 짧게 시도하고, 실패하면 호출한 폴링이 다음 차례에 새 알림을 다시 찾는다.
        try:
            page.locator(popups._BOX).filter(has_text=text).last.locator(_CONFIRM).first.click(timeout=3000)
        except Exception:
            if any(text in m for m in popups.visible_messages(page)):
                return False
        return True
    if _visible(page, text):
        button = page.locator("input[value='확인']:visible, button:has-text('확인'):visible").first
        if button.count():
            button.click()
            return True
    return False


def _shows_file(text: str, filing: Path) -> bool:
    """화면에 이 파일 이름이 보이는지. 같은 이름을 다시 올리면 홈택스가 「이름 (1).01」처럼 번호를 붙인다(2026-10-23 실측)."""
    return re.search(_name_pattern(filing), text) is not None


def _name_pattern(filing: Path) -> str:
    return re.escape(filing.stem) + r"(?: \(\d+\))?" + re.escape(filing.suffix)


def _in_progress(page) -> bool:
    text = _all_text(page)
    return any(t in text for t in PROGRESS_TEXTS)


@dataclass(frozen=True)
class Result:
    """「검증결과내역」에 떠 있는, 끝난 검증의 결과. name은 올리기 칸이 아니라 결과 칸의 파일 이름이다."""
    name: str
    lines: int
    format_errors: int
    content_errors: int
    format_failed: bool  # 형식검증 오류라 내용검증으로 가지 못함


_RESULT_NAME = re.compile(r"검증결과내역\s+([^\n]*\S)\s+형식검증\s+(대상 납세자수\s.*)", re.S)
_RESULT_NUMBERS = (r"라인\(줄\)수\s+([\d,]+)", r"오류 납세자수\s+([\d,]+)", r"오류납세자수\(확인납세자수\)\s+([\d,]+)")


def _completed(body: str) -> bool:
    return DONE_TEXT in body or FORMAT_FAIL_TEXT in body


def _result(body: str) -> Result | None:
    """본문에서 끝난 검증 결과를 읽는다. 끝나지 않았거나 칸을 읽지 못하면 None(2026-12-24 실제 화면 글의 짜임)."""
    found = _RESULT_NAME.search(body)
    if not found or not _completed(body):
        return None
    numbers = [re.search(pattern, found[2]) for pattern in _RESULT_NUMBERS]
    if not all(numbers):
        return None
    return Result(found[1].strip(), *(int(m[1].replace(",", "")) for m in numbers), FORMAT_FAIL_TEXT in body)


def _line_count(data: bytes) -> int:
    """신고 파일의 줄 수. 홈택스 「라인(줄)수」와 견준다."""
    return sum(1 for line in data.splitlines() if line.strip(b" \x1a"))


HOMETAX_HOST = "hometax.go.kr"
QUIET_POLLS = 5  # 답을 기다리는 요청이 없고 결과 칸도 그대로인 것을 이만큼 이어서 봐야 앞 결과가 다 그려진 것으로 본다
QUIET_WAIT = 30.0


class _Requests:
    """홈택스 화면이 보낸 요청(xhr·fetch) 가운데 아직 답이 오지 않은 것을 센다.

    응답에 이번 검증을 가리키는 번호가 있는지는 저장소의 화면 기록·코드에 없어 쓰지 않는다(2026-12-24)."""

    def __init__(self, page):
        self.page, self.open, self.sent = page, set(), 0
        self.answered = False  # 마지막 mark() 뒤에 보낸 요청의 답이 왔는지
        page.on("request", self._sent)
        page.on("requestfinished", self._finished)
        page.on("requestfailed", self.open.discard)

    def __enter__(self):
        return self

    def __exit__(self, *error) -> None:
        self.stop()

    def _sent(self, request) -> None:
        host = urlsplit(request.url).hostname or ""
        if request.resource_type in ("xhr", "fetch") and (host == HOMETAX_HOST or host.endswith("." + HOMETAX_HOST)):
            self.open.add(request)
            self.sent += 1

    def _finished(self, request) -> None:
        if request in self.open:
            self.open.discard(request)
            self.answered = True

    def mark(self) -> None:
        """「파일검증하기」를 누르기 직전에 부른다. 앞서 보낸 요청은 _wait_quiet에서 답이 다 왔다."""
        self.answered = False

    def idle(self) -> bool:
        return not self.open

    def note(self) -> str:
        """실행 기록에 남길 요청 상태. 주소는 경로와 홈택스 화면 동작 번호(actionId)만 적는다(다른 인수에는 개인정보가 있을 수 있다)."""
        names = []
        for request in list(self.open)[:5]:
            action = re.search(r"[?&]actionId=(\w{1,40})", request.url)
            names.append(urlsplit(request.url).path[-60:] + (f" {action[1]}" if action else ""))
        return f"보낸 요청 {self.sent}건, 안 끝난 요청 {len(self.open)}건" + (f"({', '.join(sorted(names))})" if names else "")

    def stop(self) -> None:
        self.page.remove_listener("request", self._sent)
        self.page.remove_listener("requestfinished", self._finished)
        self.page.remove_listener("requestfailed", self.open.discard)


def _fix_hint() -> str:
    return ("같은 까닭으로 다시 멈추면 홈택스 화면이 프로그램의 예상과 다른 것이라 프로그램을 고쳐야 할 수 있습니다. "
            f"멈춘 까닭은 실행 기록의 「검증 확인」 줄에 있습니다({runlog.folder()}).")


def _wait_quiet(page, requests: _Requests) -> None:
    """앞서 보낸 요청의 답(앞 검증의 결과 포함)이 모두 오고 결과 칸이 그대로일 때까지 기다린다.

    이 뒤에 누르면, 누른 다음 그려지는 것에 늦게 온 앞 결과가 섞이지 않는다."""
    seen: list = []
    held: list = []  # 살필 때마다 안 끝난 요청이 있었는지

    def quiet() -> bool:
        body = page.locator("body").inner_text()
        held.append(not requests.idle())
        if held[-1]:
            seen.clear()
            return False
        seen.append((_completed(body), _result(body)))
        return len(seen) >= QUIET_POLLS and len(set(seen[-QUIET_POLLS:])) == 1

    try:
        _wait_until(quiet, QUIET_WAIT, "앞 검증 결과", step=0.3)
    except TimeoutError:
        why = "요청이 안 끝남" if any(held[-QUIET_POLLS:]) else "결과 칸이 계속 바뀜"
        print(f"검증 확인: 누르기 전에 멈춤 · 까닭: {why} · 살핀 {len(held)}번 가운데 {sum(held)}번 요청이 남아 있었음 · "
              f"{requests.note()}", flush=True)
        raise RuntimeError(f"홈택스 화면이 앞 검증 결과를 다 불러왔는지 확인하지 못해({why}) 「파일검증하기」를 누르지 않고 멈췄습니다. "
                           + _fix_hint()) from None


STABLE_POLLS = 5  # 같은 결과가 이만큼 이어 보여야 다 그려진 것으로 본다
UNCONFIRMED_WAIT = 120.0  # 진행 표시 없이 우리 것이 아닌 결과만 떠 있을 때 기다리는 시간(초). 앞 결과가 10초쯤 남은 일이 있다


class _Validation:
    """「파일검증하기」를 누른 뒤 화면을 살펴, 방금 올린 파일의 결과라고 확인될 때만 그 결과를 돌려준다.

    본문이 달라졌는지는 근거가 아니다: 로그인 남은 시간이 1초마다 바뀌어 늘 달라진다(2026-12-24 사고 원인).
    근거는 누른 뒤 새로 그려진 결과다: 진행 표시가 뜨고 완료 표시가 사라진 것을 봤거나, 검증이 돌았고(진행 표시나 누른 뒤
    보낸 요청의 답) 결과 숫자가 새로 나왔거나 앞 결과와 달라졌다. 앞 결과가 늦게 와 섞이는 일은 누르기 전 _wait_quiet가
    막는다. 이름과 줄 수는 보조다(상속세 파일은 같은 날 만들면 이름이 모두 같다). 답을 기다리는 요청이 남아 있으면 아직
    끝난 것으로 보지 않는다."""

    def __init__(self, filing: Path, lines: int, before: str, requests):
        self.name, self.lines, self.requests = filing, lines, requests
        self.old = _result(before)
        self.started = self.ran = False
        self.busy_seen = self.cleared = False  # 누른 뒤 진행 표시를 봤는지, 완료 글이 없는 화면을 봤는지(기록용)
        self.last: Result | None = None
        self.same = 0
        self.why = "검증 결과가 나오지 않았습니다"
        self.waiting_since: float | None = None

    def _fresh(self, result: Result) -> bool:
        numbers = ("lines", "format_errors", "content_errors", "format_failed")
        return self.ran or ((self.started or self.requests.answered)
                            and (self.old is None or any(getattr(result, n) != getattr(self.old, n) for n in numbers)))

    def look(self, page) -> Result | None:
        """화면을 한 번 본다. 알림은 확인을 누르고, 결과가 우리 것으로 확인되면 돌려준다."""
        if _confirm_notice(page, RERUN_NOTICE):
            self.started, self.same, self.waiting_since = True, 0, None
            return None
        noticed = _confirm_notice(page, BUSY_NOTICE)
        busy = _in_progress(page)
        body = page.locator("body").inner_text()
        self.busy_seen = self.busy_seen or busy
        self.cleared = self.cleared or not _completed(body)
        if noticed or busy:
            self.started, self.same, self.waiting_since = True, 0, None
            self.ran = self.ran or (busy and not _completed(body))
            return None
        result = _result(body)
        self.same = self.same + 1 if result is not None and result == self.last else 0
        self.last = result
        if result is None:
            if _completed(body):
                self.why = "검증결과내역을 읽지 못했습니다"
        elif re.fullmatch(_name_pattern(self.name), result.name) is None:
            self.why = f"화면에 다른 파일의 검증 결과({result.lines}줄)가 떠 있습니다"
        elif result.lines != self.lines:
            self.why = f"화면의 결과는 {result.lines}줄인데 올린 파일은 {self.lines}줄입니다"
        elif not self._fresh(result):
            self.why = f"앞 결과와 구별되지 않습니다: {', '.join(self._missing())}"
        elif not self.requests.idle():
            self.why, self.same = "홈택스의 답이 다 오지 않았습니다", 0
        else:
            return result if self.same >= STABLE_POLLS - 1 else None
        if not _completed(body):
            self.waiting_since = None
        elif self.waiting_since is None:
            self.waiting_since = time.monotonic()
        elif time.monotonic() - self.waiting_since > UNCONFIRMED_WAIT:
            raise self.unconfirmed()
        return None

    def _missing(self) -> list[str]:
        """새 결과라고 볼 근거 가운데 보지 못한 것."""
        return [text for text, lacking in (("진행 표시를 못 봄", not self.busy_seen), ("앞의 완료 글이 안 사라짐", not self.cleared),
                                           ("요청이 안 끝남", not self.requests.idle())) if lacking] or ["결과 숫자가 앞 결과와 같음"]

    def note(self) -> str:
        """첫 실제 검증에서 무엇이 보였는지 알 수 있게, 확인됐을 때도 멈췄을 때도 실행 기록에 남기는 한 줄."""
        def yes(value) -> str:
            return "예" if value else "아니요"
        return (f"검증 확인: 진행 표시 봄 {yes(self.busy_seen)} · 완료 글 없는 화면 봄 {yes(self.cleared)} · "
                f"누르기 전 결과 있음 {yes(self.old is not None)} · 누른 뒤 답 옴 {yes(self.requests.answered)} · {self.requests.note()}")

    def unconfirmed(self) -> RuntimeError:
        print(f"검증 확인: 결과를 확인하지 못해 멈춤 · 까닭: {self.why}", flush=True)
        return RuntimeError(f"방금 올린 파일의 검증 결과인지 확인하지 못해 멈췄습니다({self.why}). 제출 목록으로 가지 않았습니다. "
                            "Chrome 화면을 새로 연 뒤 다시 진행하세요. " + _fix_hint())


def _run_validation(page, filing: Path, lines: int, requests, finish_timeout: float = 600.0) -> Result:
    """「파일검증하기」를 누르고, 방금 올린 파일의 결과로 확인될 때까지 기다린다(파일 크기에 따라 오래 걸릴 수 있음).

    검증이 돌고 있을 때 다시 누르면 「전자파일 형식검증이 진행중입니다」 알림이 뜨므로(2026-10-21 실측), 시작을 확인하지
    못했을 때만 한 번 더 누른다. 이전 검증 자료가 남아 있으면 다시 할지 묻는 알림이 뜬다(2026-10-19 실제 신고 건)."""
    watch = _Validation(filing, lines, page.locator("body").inner_text(), requests)
    found: list[Result] = []

    def look() -> bool:
        result = watch.look(page)
        if result is not None:
            found.append(result)
        return bool(found)

    try:
        for _ in range(2):
            if not watch.started:
                requests.mark()
            page.get_by_text("파일검증하기", exact=True).filter(visible=True).first.click()
            try:
                _wait_until(lambda: look() or watch.started, 20, "파일검증 시작", step=0.2)
                break
            except TimeoutError:
                pass  # 두 번째에도 시작 표시를 못 봤으면 더 누르지 않고 결과만 기다린다
        if not found:
            try:
                _wait_until(look, finish_timeout, "파일검증 완료", step=0.3)
            except TimeoutError:
                raise watch.unconfirmed() from None
    finally:
        print(watch.note(), flush=True)
    return found[0]


_LIST_FIELDS = ("사업자", "과세년월", "신고구분", "신고서종류", "신고유형", "접수여부", "과세표준", "실제납부할세액(본세)")


def _unread_fields(page) -> str:
    """제출 목록에서 읽지 못한 칸의 이름(값은 싣지 않는다). 모두 읽었거나 볼 수 없으면 빈 문자열."""
    try:
        text = page.locator("body").inner_text()
    except Exception:
        return ""
    blocks = [b for b in text.split("상호(성명)")[1:] if not re.match(r"\s*사업자", b)]  # 칸 이름만 이어진 머리글은 뺀다
    if not blocks:
        return "상호(성명)"
    missing: list[str] = []
    for block in blocks:
        if _ROW.match(block):
            continue
        name = re.match(r"\s+([^\n]+)", block)
        lacking = [] if name and not name[1].startswith(_LIST_FIELDS) else ["상호(성명)"]
        for label in _LIST_FIELDS:
            value = re.search(re.escape(label) + (r"[^\n]*" if label == "사업자" else "") + r"\s+([^\n]+)", block)
            amount = label in ("과세표준", "실제납부할세액(본세)")
            if value is None or value[1].startswith(_LIST_FIELDS) or amount and not re.match(r"-?[\d,]+", value[1]):
                lacking.append(label)
        missing += lacking or ["칸의 순서가 예상과 다름"]
    return ", ".join(dict.fromkeys(missing))


# 제출 목록 한 줄(「상호(성명)」 뒤)
_ROW = re.compile(r"\s+([^\n]+)\s+사업자(.*?)과세년월\s+([^\n]+)\s+신고구분\s+([^\n]+)\s+신고서종류\s+([^\n]+)\s+"
                  r"신고유형\s+([^\n]+)\s+접수여부\s+([^\n]+)\s+과세표준\s+(-?[\d,]+)\s+실제납부할세액\(본세\)\s+(-?[\d,]+)", re.S)


def _pending_rows(page) -> list[Pending]:
    text = page.locator("body").inner_text()
    # 행마다 "칸 이름\n\n값" 꼴로 나온다. 넓은 창은 그 앞에 칸 이름만 이어진 머리글 줄이 있고, 좁은 창
    # (창 안쪽 너비 784px, 2026-10-27 실측)은 머리글 줄이 없다. 머리글 줄로 본문을 자르면 좁은 창에서
    # 행을 모두 잃어 「제출 목록 화면을 기다리다 멈췄습니다」로 끝났다. 머리글 줄은 칸 이름 뒤에 값이
    # 없어 아래 패턴에 맞지 않으므로 자르지 않는다.
    # 줄마다 따로 읽는다. 본문 전체에 맞추면 한 칸을 못 읽은 줄의 성명에 다음 줄의 금액이 붙는다(2026-12-24).
    rows, unread = [], 0
    blocks = text.split("상호(성명)")[1:]
    for block in blocks:
        m = _ROW.match(block)
        if m:
            front = re.search(r"(?<!\d)(\d{6})\s*-", m[2])
            rows.append(Pending(m[1], m[3], m[5].strip(), m[7], int(m[8].replace(",", "")), int(m[9].replace(",", "")),
                                kind=m[4].strip(), filing_type=m[6].strip(), id_front=front[1] if front else ""))
        elif not re.match(r"\s*사업자", block):  # 칸 이름만 이어진 머리글이 아니면 읽지 못한 줄이다
            unread += 1
    total = re.findall(r"총\s*([\d,]+)\s*건", blocks[-1]) if blocks else []
    for row in rows:
        row.listed = max(len(rows) + unread, int(total[-1].replace(",", ""))) if total else 0
    return rows


LIST_SAME = 4  # 같은 목록을 이만큼 이어서 읽어야 다 그려진 것으로 본다
LIST_STEP = 0.4
LIST_WAIT = 10.0  # 목록이 다 그려지거나 우리 건이 늦게 나올 때 기다리는 시간(초)


def _complete(rows: list[Pending]) -> bool:
    """읽은 줄 수가 화면의 전체 건수와 같은지. 건수를 못 읽었거나 다음 쪽이 있으면 거짓이다."""
    return bool(rows) and all(row.listed == len(rows) for row in rows)


def _settled_rows(page, accept=lambda rows: True) -> list[Pending]:
    """다 그려져 더 바뀌지 않고 accept도 맞는 제출 목록. 시간 안에 그렇게 되지 않으면 마지막으로 읽은 것을 준다."""
    seen: list[list[Pending]] = []

    def settled() -> bool:
        seen.append(_pending_rows(page))
        return (len(seen) >= LIST_SAME and all(rows == seen[-1] for rows in seen[-LIST_SAME:])
                and _complete(seen[-1]) and accept(seen[-1]))

    try:
        _wait_until(settled, LIST_WAIT, "제출 목록", step=LIST_STEP)
    except TimeoutError:
        pass
    return seen[-1] if seen else []


PENDING_BUSY_NOTICE = "검증작업이 진행중입니다"  # 화면은 완료인데 서버 처리가 덜 끝났을 때 제출하러 가기에 뜬다(2026-10-23 실측)


WARNING_PREFIX = "경고 확인 필요"  # 일괄 신고가 이 머리말로 실패와 구별한다
_WARNING_DIALOG = "div.w2group"  # 경고 확인 창: 취소·확인·닫기(…_wframe_btn_cancel/confirm/close), 2026-10-27 실측
_WARNING_ROW_BUTTON = "input[id$='_btn_warning']:visible"  # 내용검증(경고/안내) 탭의 납세자별 [경고내역]
_WARNING_GRID = "table[id$='ErrBrkdInqrDVOListDes_body_table']:visible"  # 「신고서 오류내역 조회」 표


def _read_content_warnings(page, timeout: float = 20.0) -> list[str]:
    """경고 확인 창의 [확인](경고 목록 보기)만 누르고 [경고내역] 표에서 「[메시지유형] 항목명: 내용」을 읽는다.

    [취소]는 「그대로 신고서를 제출」로 이어지므로 절대 누르지 않는다. 버튼을 하나로 확정하지 못하거나 읽지
    못하면 빈 목록을 돌려준다(호출한 쪽은 어느 경우든 제출하지 않고 멈춘다)."""
    try:
        dialog = page.locator(_WARNING_DIALOG).filter(has_text=CONTENT_WARNING_TEXT).filter(
            has=page.locator(_CONFIRM)).last
        confirm = dialog.locator(_CONFIRM)
        if confirm.count() != 1 or confirm.first.get_attribute("value") != "확인":
            return []
        confirm.first.click(timeout=3000)
        _wait_until(lambda: page.locator(_WARNING_ROW_BUTTON).count() > 0, timeout, "경고내역 버튼")
        page.locator(_WARNING_ROW_BUTTON).first.click(timeout=3000)
        table: list = []

        def filled() -> bool:  # 표 틀이 먼저 뜨고 행은 나중에 채워진다(2026-10-27 실측)
            if not page.locator(_WARNING_GRID).count():
                return False
            grid = page.locator(_WARNING_GRID).first
            head = grid.evaluate("e => [...e.querySelectorAll('thead th, thead td')].map(c => c.innerText.trim())")
            rows = grid.evaluate("e => [...e.querySelectorAll('tbody tr')].map(r => [...r.querySelectorAll('td')]"
                                 ".map(c => c.innerText.trim()))")
            rows = [row for row in rows if len(row) == len(head) and any(row)]
            table[:] = [head, rows]
            return bool(rows)

        _wait_until(filled, timeout, "경고내역 표")
        head, rows = table
        kind, item, text = (head.index(name) for name in ("메시지유형", "항목명", "내용검증 오류내역"))
        return [f"[{row[kind]}] {row[item]}: {' '.join(row[text].split())}" for row in rows]
    except Exception:
        return []


def _warning_message(warnings: list[str]) -> str:
    detail = " / ".join(warnings) if warnings else "경고 내용을 읽지 못했습니다"
    return (f"{WARNING_PREFIX}: {detail}. 제출하지 않고 멈췄습니다. "
            "Chrome 화면에서 확인한 뒤 제출할지 직접 정하세요.")


def _open_pending(page, attempts: int = 10, timeout: float = 30.0) -> None:
    """「제출하러 가기」를 눌러 제출 목록을 연다. 검증작업 진행중 알림이면 닫고 잠시 뒤 다시 누른다.

    알림이 말하는 [내용검증결과확인] 버튼은 화면에 없다(2026-10-23 실측)."""
    for _ in range(attempts):
        page.get_by_text("제출하러 가기", exact=True).filter(visible=True).first.click()
        busy: list = []

        def ready() -> bool:
            if CONTENT_WARNING_TEXT in _all_text(page):
                raise RuntimeError(_warning_message(_read_content_warnings(page)))
            if _confirm_notice(page, PENDING_BUSY_NOTICE):
                busy.append(True)
                return True
            return bool(_pending_rows(page))  # 다 그려졌는지는 _settled_rows가 본다

        try:
            _wait_until(ready, timeout, "제출 목록")
        except TimeoutError:
            raise RuntimeError(f"제출 목록을 한 줄도 읽지 못해 멈췄습니다(읽지 못한 칸: {_unread_fields(page) or '확인 못 함'}). "
                               "목록이 비어 있거나 홈택스 화면의 짜임이 예상과 다릅니다. 자동 제출하지 않습니다."
                               + _leave_list(page)) from None
        if not busy:
            return
        time.sleep(3)
    raise TimeoutError("홈택스가 검증작업 진행중이라며 제출 목록을 열지 않습니다. 잠시 뒤 다시 시도하세요.")


def validate(tax: str, filing: Path) -> list[Pending]:
    check_file(tax, filing)
    with checkpoint.locked(), hometax_page() as page:
        data = filing.read_bytes()
        original = hashlib.sha256(data).hexdigest()
        state = checkpoint.read()
        checkpoint.assert_not_submitted(state, original)
        checkpoint.forget(state)  # 앞 실행의 파일·목록 짝. 이번 확인이 끝나야 새로 적는다
        print("STEP 파일변환신고 화면 열기", flush=True)
        requests = _Requests(page)
        try:
            _open_conversion(page, tax, filing)
            _wait_quiet(page, requests)
            print("STEP 파일 올리기", flush=True)
            # 원본을 이름 그대로 올린다. 국세청 설명서의 이름은 날짜 8자리+서식코드 7자리.상세코드 2자리다(2026-12-24).
            _file_frame(page).locator("input[type=file]").first.set_input_files(str(filing))
            # 업로더 목록에 파일 이름이 보이면 바로 검증한다(최대 10초, 안 보여도 진행).
            try:
                _wait_until(lambda: _shows_file(_frame_text(_file_frame(page)), filing), 10, "파일 목록")
            except TimeoutError:
                pass
            _wait_quiet(page, requests)
            print("STEP 형식·내용 검증", flush=True)
            result = _run_validation(page, filing, _line_count(data), requests)
        finally:
            requests.stop()
        if result.format_failed:
            # 형식검증 오류면 내용검증 완료 문구가 나오지 않는다(2026-10-27 상속세 실측).
            raise RuntimeError("형식검증 오류: 내용검증할 자료가 없습니다. 홈택스 화면의 형식검증 오류내용을 확인하세요.")
        if result.format_errors or result.content_errors:
            raise RuntimeError(f"검증 오류: 형식 {result.format_errors}명, 내용 {result.content_errors}명")
        for _ in range(5):  # 다시 누른 탓에 남은 「형식검증이 진행중」 알림이 버튼을 가리지 않게 모두 닫는다
            if not _confirm_notice(page, BUSY_NOTICE):
                break
            time.sleep(0.3)
        print("STEP 미제출 목록 확인", flush=True)  # 「STEP 제출」과 겹치지 않게(화면이 그 문구로 제출 여부를 본다)
        _open_pending(page)
        _watch_confirm(page)
        row = _our_row(page, tax, filing)
        if original != checkpoint.digest(filing):
            raise RuntimeError("검증 도중 원본 신고 파일이 바뀌었습니다. 다시 검증하세요.")
        amounts = file_amounts(tax, filing)
        if amounts:
            row.computed_tax = amounts["computed_tax"]
            row.surcharge = amounts["surcharge"]
        if row.listed > 1:  # 검증만 할 때는 알리고, 제출 단계는 _bound_row가 막는다
            row.note = f"제출 목록에 다른 신고 {row.listed - 1}건이 함께 있습니다."
            print(row.note, flush=True)
        checkpoint.remember(state, original, row, page)
        return [row]


def _our_row(page, tax: str, filing: Path) -> Pending:
    """제출 목록에서 올린 파일과 맞는 미제출 신고 한 건. 목록을 끝까지 읽지 못했거나, 맞는 것이 없거나 둘 이상이면
    첫 화면으로 옮기고 멈춘다."""
    def matching(rows) -> list[Pending]:
        return [row for row in rows if _unsubmitted(row) and not compare_with_file(tax, filing, row)[1]]

    rows = _settled_rows(page, matching)
    found = matching(rows)
    if not _complete(rows):
        stop = _incomplete_text(page, rows)
    elif len(found) == 1:
        return found[0]
    elif found:
        stop = f"제출 목록에 올린 파일과 맞는 미제출 신고가 {len(found)}건이라 하나로 정하지 못했습니다. 자동 제출하지 않습니다."
    elif len(rows) == 1 and _unsubmitted(rows[0]):
        lines, stop = compare_with_file(tax, filing, rows[0])
        print(COMPARE_STEP, flush=True)
        print("\n".join(lines), flush=True)
    else:
        stop = (f"제출 목록 {len(rows)}건 가운데 올린 파일과 맞는 미제출 신고를 확인하지 못했습니다. "
                "자동 제출하지 않습니다.")
    raise RuntimeError(stop + _leave_list(page))


def _incomplete_text(page, rows: list[Pending]) -> str:
    fields = _unread_fields(page)
    total = f"전체 {rows[0].listed}건" if rows and rows[0].listed else "전체 건수를 못 읽음"
    return (f"제출 목록을 끝까지 읽지 못했습니다({total}, 읽은 줄 {len(rows)}건{', 읽지 못한 칸: ' + fields if fields else ''}). 다른 신고가 함께 있을 수 있어 멈췄습니다. "
            "자동 제출하지 않습니다.")


def _same_filing(one: Pending, other: Pending) -> bool:
    """접수여부만 빼고 같은 신고의 줄인지."""
    names = ("name", "id_front", "period", "kind", "form", "filing_type", "tax_base", "payable")
    return all(getattr(one, n) == getattr(other, n) for n in names)


def _unsubmitted(row) -> bool:
    return row.status.startswith("미제출")


def _leave_list(page) -> str:
    """다른 신고의 제출 목록을 화면에 남겨 두지 않는다. 옮기지 못했으면 덧붙일 말을 돌려준다."""
    try:
        page.goto(MAIN_URL)
        return ""
    except Exception:
        return " 화면을 첫 화면으로 옮기지 못했습니다. 제출 목록이 그대로 떠 있을 수 있습니다."


def _bound_row(page, state: dict, sha256: str, filing: Path) -> tuple[Pending, list[str]]:
    """제출 단계 바로 앞: 화면이 validate가 확인한 목록 그대로이고 우리 신고 한 건뿐인지 본다. (그 줄, 대조 줄들).

    다른 신고가 함께 있으면 멈춘다. 「전자파일 제출하기」가 고른 건만 제출하는지 실제 화면에서 확인하지 못했다."""
    rows = _settled_rows(page)
    if not _complete(rows):
        raise RuntimeError(_incomplete_text(page, rows) + _leave_list(page))
    if len(rows) > 1:
        raise RuntimeError(f"제출 목록에 다른 신고가 함께 있어 멈췄습니다(모두 {len(rows)}건). 제출 단추가 다른 신고까지 "
                           "제출할 수 있습니다. 홈택스에서 다른 신고를 먼저 정리한 뒤 다시 진행하세요." + _leave_list(page))
    if not _unsubmitted(rows[0]):
        raise RuntimeError("제출 목록이 한 건의 미제출 신고가 아닙니다. 다시 검증하세요." + _leave_list(page))
    try:
        checkpoint.assert_current(state, sha256, rows[0], page)
    except RuntimeError as exc:  # 검증 뒤 다른 신고의 목록으로 바뀌었을 수 있다
        raise RuntimeError(str(exc) + _leave_list(page)) from None
    lines, stop = compare_with_file(_file_tax(filing), filing, rows[0])
    if stop:
        print(COMPARE_STEP, flush=True)
        print("\n".join(lines), flush=True)
        raise RuntimeError(stop + _leave_list(page))
    return rows[0], lines


def _login_or_raise() -> None:
    message = login()
    print(message)
    if not (message.endswith("로그인했습니다.") or message.startswith("이미")):
        raise RuntimeError(message)


def _with_relogin(action):
    """로그인(되어 있으면 그대로) 뒤 action(). 세션이 끊겨 있었으면 한 번만 다시 로그인하고 다시 한다."""
    _login_or_raise()
    try:
        return action()
    except SessionExpired:
        print("STEP 로그인: 끊긴 로그인 다시 하기", flush=True)
        _login_or_raise()
        return action()


def prepare(tax: str, filing: Path) -> list[Pending]:
    """로그인(되어 있으면 그대로) → 파일 올리기 → 검증 → 제출 목록. 제출은 하지 않는다."""
    return _with_relogin(lambda: validate(tax, filing))


def _open_conversion_logged_in(tax: str) -> None:
    def action():
        with hometax_page() as page:
            _open_conversion(page, tax)
    _with_relogin(action)


def submit(filing: Path, out_dir: Path) -> dict[str, str]:
    """validate가 남긴 제출 목록을 제출하고 접수증(세액이 있으면 납부서도) PDF를 out_dir에 저장한다.

    제출 목록이 이번 파일 한 건의 미제출 신고인지 본다(_bound_row).
    """
    with checkpoint.locked(), hometax_page() as page:
        sha256 = checkpoint.digest(filing)
        state = checkpoint.read()
        checkpoint.assert_not_submitted(state, sha256)
        row, _ = _bound_row(page, state, sha256, filing)
        # 프로그램이 제출 단추를 누르는 길은 사용자가 Windows 확인 창에서 「예」를 누를 때만 열린다(2026-12-18).
        details = [f"신고 파일: {filing.name}", f"제출 목록: {row.name} {row.form} 납부할 세액 {row.payable:,}원"]
        with submit_guard.user_approved("홈택스 「전자파일 제출하기」와 확인 창·제출 전자서명", details):
            row, _ = _bound_row(page, state, sha256, filing)  # 확인 창이 떠 있는 동안 목록이 바뀌었을 수 있다
            checkpoint.mark_submitting(state, sha256)
            print("STEP 제출", flush=True)  # 이 뒤에 취소하면 접수됐을 수 있다(화면이 경고한다)
            submit_guard.check("전자파일 제출하기")
            page.get_by_text("전자파일 제출하기", exact=False).filter(visible=True).last.click()
            _confirm(page, "정상 변환된 신고서를 제출합니다")
            if sha256 != checkpoint.digest(filing):
                raise RuntimeError("제출 확인 도중 신고 파일이 바뀌었습니다. 접수 여부를 확인하고 다시 검증하세요.")
            # 증여세는 두 번째 확인이 뜨지만 양도소득세는 첫 확인만으로 접수된다(2026-10-23 실측).
            _wait_until(lambda: _visible(page, "접수 되었습니다") or login_module._cert_password(page) is not None
                        or any("신고서를 제출하시겠습니까" in m for m in popups.visible_messages(page)), 30, "제출 확인")
            if any("신고서를 제출하시겠습니까" in m for m in popups.visible_messages(page)):
                _confirm(page, "신고서를 제출하시겠습니까")
            _wait_receipt(page)
        return _after_accepted(page, filing, state, sha256, row, out_dir)


def _after_accepted(page, filing: Path, state: dict, sha256: str, row, out_dir: Path) -> dict[str, str]:
    """접수 완료 화면에서 접수번호를 읽어 이력에 남기고 접수증(·납부서)을 받는다."""
    found = re.search(r"\d{3}-\d{4}-\d-\d{6,}", page.locator("body").inner_text())
    if found is None:  # 제출 기록은 submitting으로 남아 자동 재제출하지 않는다
        raise RuntimeError("접수 완료 화면에서 접수번호를 읽지 못했습니다. 홈택스 신고내역에서 접수 여부를 확인하고, "
                           "접수됐으면 `py -m hometax.conversion receipt <접수번호> <폴더> <세목>`으로 접수증을 받으세요.")
    receipt_no = found[0]
    print(f"접수번호: {receipt_no}", flush=True)  # 접수증 저장이 실패해도 번호는 남긴다
    checkpoint.mark_submitted(state, sha256, receipt_no)
    page.get_by_text("닫기", exact=True).filter(visible=True).last.click()
    expected = 2 if (installment(filing) or 0) > 0 else None
    return _save_receipts(page, receipt_no, out_dir, bool(row.payable), expected)


COMPARE_STEP, COMPARE_PREFIX = checkpoint.COMPARE_STEP, checkpoint.COMPARE_PREFIX  # 신고 창이 이 줄들을 찾는다
SAME, DIFFERENT, UNKNOWN = checkpoint.COMPARE_SAME, "다름", "확인 못 함"


_MASKS = "*○〇◯●"  # 화면이 성명 일부를 가릴 때 쓰는 글자(전각 ＊는 아래에서 *가 된다)


def _plain_name(name: str) -> str:
    """견주기 전의 성명: 전각·반각을 맞추고(NFKC), 영문은 소문자로, 띄어쓰기는 뺀다. wetax/workflow.mjs와 같다."""
    return "".join(unicodedata.normalize("NFKC", name).lower().split())


def _name_verdict(file_name: str, screen_name: str) -> tuple[str, str]:
    """(같음·다름·확인 못 함, 사유). 띄어쓰기, 전각·반각, 영문 대소문자 차이는 무시한다. 화면 성명이 비었거나 글자가
    없으면 확인 못 함이다. 화면 성명이 가림표(*·○·＊ 등)로 가려져 있으면 보이는 글자가 다를 때만 다름이고, 같아도
    같음으로 보지 않는다. 「외 1명」처럼 덧붙은 글자는 다름이다."""
    file_name, screen_name = _plain_name(file_name), _plain_name(screen_name)
    if not file_name:
        return UNKNOWN, "신고 파일에서 성명을 읽지 못함"
    if not any(ch.isalnum() for ch in screen_name):
        return UNKNOWN, "화면에서 성명을 읽지 못함"
    if any(ch in _MASKS for ch in screen_name):
        if len(screen_name) == len(file_name) and any(
                shown not in _MASKS and shown != real for shown, real in zip(screen_name, file_name)):
            return DIFFERENT, ""
        return UNKNOWN, "화면의 성명이 가려져 있음"
    return (SAME, "") if file_name == screen_name else (DIFFERENT, "")


def _verdict_text(verdict: str, reason: str) -> str:
    if verdict == SAME:
        return SAME
    if verdict == DIFFERENT:
        return f"★ {DIFFERENT} ★ 제출 단추를 누르기 전에 확인하세요"
    return f"{UNKNOWN}({reason}). Chrome 화면에서 직접 확인하세요"


STOP, SHOW = "멈춤", "표시만"
# 성명·과세표준이 다를 때 세목별로 어떻게 할지. 여기서만 고른다(2026-12-24, 지금은 모두 멈춤). 「표시만」이어도 신고유형·
# 과세년월·신고서종류·주민등록번호 앞자리가 다르거나 사람을 가를 근거가 없으면 멈춘다.
MISMATCH_POLICY = {
    "양도소득세": {"성명": STOP, "과세표준": STOP},
    "증여세": {"성명": STOP, "과세표준": STOP},
    "상속세": {"성명": STOP, "과세표준": STOP},
}
_DETAILS = {"01": "정기", "02": "수정", "03": "기한후", "04": "경정"}  # 신고구분상세코드(국세청 파일설명서 6절)
_FORM_WORDS = {"양도소득세": "양도", "증여세": "증여", "상속세": "상속"}


@dataclass(frozen=True)
class FileFacts:
    """제출 목록과 견줄 신고 파일의 값. 읽지 못한 것은 빈 값이다."""
    people: tuple[tuple[str, str], ...]  # (성명, 주민등록번호 앞 6자리)
    detail: str  # 정기·수정·기한후·경정
    kind: str  # 양도소득세의 예정·확정
    period: str  # 과세기간 YYYYMM(증여는 증여한 달, 상속은 상속개시한 달)


def _file_facts(tax: str, filing: Path) -> FileFacts:
    """01·02 레코드의 고정 자리에서 읽는다(양도석사 hometax_file·gift_filing·inheritance_filing의 레이아웃).

    상속세는 목록에 신고인과 피상속인 가운데 누가 나오는지 실제 화면에서 확인하지 못해 둘 다 준다(02 레코드: 신고인
    성명 10~39·번호 40~52, 피상속인 성명 210~239·번호 240~252바이트)."""
    try:
        records = {line[:2]: line for line in reversed(filing.read_bytes().splitlines())}
    except OSError:
        records = {}
    first, second = records.get(b"01", b""), records.get(b"02", b"")

    def text(record: bytes, start: int, end: int) -> str:
        return record[start:end].decode("cp949", "replace").strip()

    def front(number: str) -> str:
        return number[:6] if re.fullmatch(r"\d{13}", number) and number[:6] != "000000" else ""

    if tax == "상속세":
        people = [(text(second, 9, 39), front(text(second, 39, 52))), (text(second, 209, 239), front(text(second, 239, 252)))]
    else:
        people = [(_owner(filing), front(text(second if tax == "증여세" else first, 9, 22)))]
    if tax == "양도소득세":
        kind, period, detail = text(first, 26, 28), text(first, 29, 35), text(first, 35, 37)
    else:
        kind, period, detail = "", text(first, 32, 38), text(first, 26, 28)
    return FileFacts(tuple(p for p in people if any(p)), _DETAILS.get(detail, ""), {"03": "예정", "01": "확정"}.get(kind, ""),
                     period if re.fullmatch(r"\d{4}(0[1-9]|1[0-2])", period) else "")


def _one_word(text: str, words) -> str:
    """text에 든 낱말이 words 가운데 하나뿐이면 그 낱말."""
    found = [word for word in words if word in "".join(text.split())]
    return found[0] if len(found) == 1 else ""


def _screen_period(text: str) -> str:
    found = re.search(r"(\d{4})\s*[년./-]?\s*(\d{1,2})(?!\d)", text)
    return f"{found[1]}{int(found[2]):02d}" if found else ""


def _verdict(file_value: str, screen_value: str) -> str:
    return UNKNOWN if not file_value or not screen_value else SAME if file_value == screen_value else DIFFERENT


def _person(tax: str, people, screen: str, front: str) -> tuple[str, str, str, str, bool]:
    """(견준 성명, 성명 판정, 사유, 앞자리 판정, 사람을 가를 근거가 있는지). 근거는 주민등록번호 앞자리나 온전한 성명이다.

    파일의 사람마다 성명과 앞자리를 함께 견줘 가장 잘 맞는 사람으로 정한다(신고인 성명에 피상속인 앞자리를 섞지 않는다)."""
    found = []
    for name, number in people or [("", "")]:
        verdict, reason = _name_verdict(name, screen)
        whole = verdict == SAME
        if verdict == DIFFERENT:
            plain, shown = _plain_name(name).rstrip("\ufffd"), _plain_name(screen)
            if tax == "상속세" and plain and re.fullmatch(re.escape(plain) + r"외\d+[명인]", shown):
                verdict, reason, whole = UNKNOWN, "화면의 성명에 「외 N명」이 붙어 있음", True
            elif len(name.encode("cp949", "replace")) >= 29 and shown.startswith(plain):
                verdict, reason = UNKNOWN, "신고 파일의 성명 칸(30바이트)이 가득 차 뒤가 잘렸을 수 있음"
        same_front = _verdict(number, front)
        found.append((name, verdict, reason, same_front, whole or same_front == SAME))
    order = (SAME, UNKNOWN, DIFFERENT)
    return min(found, key=lambda f: ((f[1], f[3]).count(DIFFERENT), not f[4], order.index(f[1]), order.index(f[3])))


def compare_with_file(tax: str, filing: Path, row) -> tuple[list[str], str]:
    """신고 파일과 홈택스 제출 목록의 한 줄을 견준 줄들과, 멈춰야 하면 그 사유(아니면 빈 문자열).

    신고유형(정기·수정·기한후), 예정·확정, 과세년월, 신고서종류, 주민등록번호 앞자리는 다르면 멈춘다(2026-12-24: 같은
    사람의 다른 신고도 성명과 과세표준 0원이 같다). 앞의 넷은 읽지 못해도 멈춘다. 성명·과세표준이 다를 때는
    MISMATCH_POLICY를 따른다. 주민등록번호 앞자리나 온전한 성명이 맞지 않으면 사람을 가를 근거가 없어 멈춘다.
    읽지 못한 값은 「같음」으로 보이지 않는다. 주민등록번호 앞자리는 값을 출력하지 않는다."""
    facts = _file_facts(tax, filing)
    screen = (row.name or "").strip()
    name, verdict, reason, number, person = _person(tax, facts.people, screen, row.id_front)
    owner = "·".join(dict.fromkeys(p[0] for p in facts.people if p[0]))
    lines = [f"{COMPARE_PREFIX}성명: 파일 「{owner or '못 읽음'}」 / 화면 「{screen or '못 읽음'}」 → "
             + _verdict_text(verdict, reason)]
    amounts = file_amounts(tax, filing) if tax in TAXES else None
    if amounts is None:
        base, shown, why = UNKNOWN, "못 읽음", "신고 파일에서 과세표준을 읽지 못함"
    else:
        base, shown, why = SAME if amounts["tax_base"] == row.tax_base else DIFFERENT, f"{amounts['tax_base']:,}원", ""
        if amounts["tax_base"] < 0 and row.tax_base == 0:
            base, why = UNKNOWN, "파일의 과세표준이 음수라 화면에는 0으로 보일 수 있음"
    lines.append(f"{COMPARE_PREFIX}과세표준: 파일 {shown} / 화면 {row.tax_base:,}원 → {_verdict_text(base, why)}")

    details = _one_word(row.filing_type, _DETAILS.values())
    fixed = [("신고유형", _verdict(facts.detail, details), facts.detail, row.filing_type),
             ("과세년월", _verdict(facts.period, _screen_period(row.period)), facts.period, row.period),
             ("신고서종류", _verdict(_FORM_WORDS.get(tax, ""), _one_word(row.form, _FORM_WORDS.values())), tax, row.form)]
    if tax == "양도소득세":
        fixed.append(("예정·확정", _verdict(facts.kind, _one_word(row.kind + row.form, ("예정", "확정"))), facts.kind, row.kind))
    for label, state, mine, theirs in fixed:
        if state != SAME:
            lines.append(f"{COMPARE_PREFIX}{label}: 파일 {mine or '못 읽음'} / 화면 「{theirs or '못 읽음'}」 → "
                         + _verdict_text(state, "파일이나 화면에서 읽지 못함"))
    if number != SAME:
        lines.append(f"{COMPARE_PREFIX}주민등록번호 앞자리 → {_verdict_text(number, '파일이나 화면에서 읽지 못함')}")

    policy = MISMATCH_POLICY.get(tax, {})
    different = [label for label, state in (("성명", verdict), ("과세표준", base))
                 if state == DIFFERENT and policy.get(label, STOP) == STOP]
    different += [label for label, state, _, _ in fixed if state == DIFFERENT]
    if number == DIFFERENT:
        different.append("주민등록번호 앞자리")
    unread = [label for label, state, _, _ in fixed if state == UNKNOWN] + (["과세표준"] if amounts is None else [])
    if different:
        who = f"(파일 {owner}, 화면 {screen})" if verdict == DIFFERENT else ""
        return lines, (f"신고 파일과 홈택스 제출 목록이 다릅니다: {', '.join(different)}{who}. 제출하지 않고 멈췄습니다. "
                       "다른 신고의 목록일 수 있으니 「전자파일 제출하기」를 누르지 말고, 신고 파일을 확인한 뒤 다시 진행하세요.")
    if not person or unread:
        what = "누구의 신고인지 가를 성명이나 주민등록번호 앞자리가 없음" if not person else f"읽지 못한 항목: {', '.join(unread)}"
        return lines, (f"홈택스 제출 목록이 올린 파일의 신고인지 확인하지 못했습니다({what}). 제출하지 않고 멈췄습니다. "
                       "「전자파일 제출하기」를 누르지 말고 다시 진행하세요.")
    return lines, ""


def _file_tax(filing: Path) -> str:
    """신고 파일 01 레코드 서식코드로 본 세목. 모르면 빈 문자열."""
    form = filing.read_bytes()[2:9].decode("ascii", "replace")
    return next((name for name, (_, code) in TAXES.items() if code and form.startswith(code)), "")


USER_SUBMIT_WAIT = 30 * 60  # 사용자가 「전자파일 제출하기」를 누르기를 기다리는 시간(초)
USER_SUBMIT_PROMPT = ("Chrome 홈택스 화면에서 제출 목록을 확인하고 「전자파일 제출하기」와 확인 창을 직접 누르세요. "
                      "접수 완료 화면이 보이면 이어서 접수증·납부서를 받습니다.")


def wait_for_user_submit(filing: Path, out_dir: Path, timeout: float = USER_SUBMIT_WAIT,
                         poll: float = 1.0) -> dict[str, str]:
    """validate가 남긴 제출 목록에서 멈추고 사용자가 직접 제출하기를 기다린다. 프로그램은 제출 단추·확인 창·
    인증서 서명창을 누르지 않는다. 「접수 되었습니다」가 보이면 접수증(·납부서)을 받는다.

    기다리는 동안은 이력을 submitting으로 둔다(사용자가 눌렀을 수 있으므로 자동 재제출하지 않는다). 시간이 다 됐는데
    제출 목록에 이번 신고가 그대로 「미제출」이면 누르지 않은 것이므로 이력을 되돌리고 멈춘다. 기다리는 동안에도 목록을 계속
    읽어, 우리 신고 한 건이 아니게 되면 화면을 옮기고 멈춘다(사용자가 확인 창·서명창을 누르는 중이거나 누른 뒤면 알리기만 한다)."""
    with checkpoint.locked(), hometax_page() as page, _Requests(page) as requests:
        sha256 = checkpoint.digest(filing)
        state = checkpoint.read()
        checkpoint.assert_not_submitted(state, sha256)
        _watch_confirm(page)
        row, lines = _bound_row(page, state, sha256, filing)  # 이력을 submitting으로 남기기 전에 멈춘다
        checkpoint.mark_submitting(state, sha256)
        print(COMPARE_STEP, flush=True)
        print("\n".join(lines), flush=True)  # 「STEP 제출 대기」 바로 앞: 사용자가 누르기 전에 본다
        print("STEP 제출 대기(사용자가 직접 제출)", flush=True)  # 「STEP 제출」을 담아 취소 때 화면이 접수 가능성을 알린다
        print(USER_SUBMIT_PROMPT, flush=True)
        deadline = time.monotonic() + timeout
        changed = 0
        while time.monotonic() < deadline:
            if _visible(page, "접수 되었습니다"):
                if sha256 != checkpoint.digest(filing):
                    raise RuntimeError("기다리는 동안 신고 파일이 바뀌었습니다. 접수 여부를 홈택스에서 확인하세요.")
                print("STEP 접수 확인(사용자 제출)", flush=True)
                return _after_accepted(page, filing, state, sha256, row, out_dir)
            if checkpoint.cancel_requested():
                if _give_back_if_untouched(page, state, sha256, row, requests):
                    raise RuntimeError("취소했습니다. 제출 단추를 누르기 전이라 제출하지 않았습니다. 다시 진행할 수 있습니다.")
                raise checkpoint.NeedsCheck("취소했습니다. " + checkpoint.NEEDS_CHECK_TEXT)
            changed = changed + 1 if _list_changed(page, row) else 0
            if changed == 2:  # 두 번 이어서 달랐다(그려지는 중이 아님)
                print(COMPARE_STEP, flush=True)
                print(f"{COMPARE_PREFIX}제출 목록: 기다리는 동안 우리 신고 한 건이 아니게 바뀜 → "
                      + _verdict_text(DIFFERENT, ""), flush=True)
            if changed >= 2 and not _submitting_now(page, requests) and not _visible(page, "접수 되었습니다"):
                text = "기다리는 동안 제출 목록이 바뀌어 멈췄습니다. 다른 신고가 함께 제출될 수 있습니다. "
                if _give_back_if_untouched(page, state, sha256, row, requests):
                    raise RuntimeError(text + "제출 단추를 누르기 전이라 제출하지 않았습니다. 다시 진행하세요.")
                raise checkpoint.NeedsCheck(text + checkpoint.NEEDS_CHECK_TEXT + _leave_list(page))
            time.sleep(poll)
        if _give_back_if_untouched(page, state, sha256, row, requests):
            raise TimeoutError(f"{int(timeout // 60)}분 동안 제출 단추를 누르지 않아 제출하지 않았습니다. 다시 진행할 수 있습니다.")
        raise checkpoint.NeedsCheck(f"{int(timeout // 60)}분 동안 접수 완료 화면을 보지 못했습니다. "
                                    + checkpoint.NEEDS_CHECK_TEXT + " 접수됐으면 "
                                    "`py -m hometax.conversion receipt <접수번호> <폴더> <세목>`으로 접수증을 받습니다.")


def _list_changed(page, row: Pending) -> bool:
    """제출 목록이 보이는데 우리 신고 한 건이 아닌지. 목록이 사라진 것은 제출이 넘어가는 중일 수 있어 바뀐 것으로 보지 않는다."""
    rows = _pending_rows(page)
    return bool(rows) and not (_complete(rows) and len(rows) == 1 and _same_filing(rows[0], row))


# 사용자가 화면 안 알림의 「확인」을 누른 것을 페이지에 적어 둔다(누르지는 않는다). 알림이 닫힌 뒤 요청이 가는 동안에도 목록은 그대로
# 「미제출」이라, 이 흔적이 없으면 제출하지 않은 것으로 잘못 본다(2026-12-24 검토). hold는 화면을 옮기기 직전에 클릭을 막는다.
_WATCH_JS = """() => {
  if (window.yangdoseoksaWatch) return;
  const watch = window.yangdoseoksaWatch = {confirmed: false, hold: false};
  window.addEventListener('click', event => {
    if (watch.hold) { event.stopImmediatePropagation(); event.preventDefault(); return; }
    if (event.target.closest && event.target.closest("[id$='_wframe_btn_confirm']")) watch.confirmed = true;
  }, true);
}"""
_HOLD_JS = """() => {
  const watch = window.yangdoseoksaWatch;
  if (!watch) return 'unknown';
  if (watch.confirmed) return 'confirmed';
  watch.hold = true;
  return 'held';
}"""
_CONFIRMED_JS = "() => window.yangdoseoksaWatch && window.yangdoseoksaWatch.confirmed ? 'confirmed' : ''"
_FREE_JS = "() => { if (window.yangdoseoksaWatch) window.yangdoseoksaWatch.hold = false; }"


def _watch_confirm(page) -> None:
    page.evaluate(_WATCH_JS)


def _submitting_now(page, requests: _Requests) -> bool:
    """사용자가 확인 창이나 인증서 서명창을 누르는 중이거나, 확인을 눌러 제출이 가는 중일 수 있는지."""
    return (bool(popups.visible_messages(page)) or login_module._cert_password(page) is not None
            or page.evaluate(_CONFIRMED_JS) == "confirmed" or not requests.idle())


def _give_back_if_untouched(page, state: dict, sha256: str, row: Pending, requests: _Requests) -> bool:
    """사용자가 제출하지 않은 것이 확실할 때만 이력을 되돌리고 True. 모르면 미제출로 적지 않는다(이력은 submitting).

    되돌리는 조건(2026-12-11 검토): 화면 안 알림(확인 창)과 인증서 서명창이 없고, 끝까지 읽은 제출 목록에 이번 신고(row)가
    「미제출」로 하나 있으며, 「접수 되었습니다」가 없고, 확인 창의 「확인」을 누른 흔적과 답을 기다리는 요청이 없다. 그다음 화면을 제출 단추가 없는 홈택스 첫 화면으로 옮기고, 옮겨져 제출 단추가
    보이지 않는 것을 확인한 뒤에만 지운다. 되돌린 직후 남은 화면에서 사용자가 제출해 기록과 어긋나는 일을 막는다."""
    try:
        if _submitting_now(page, requests):
            return False
        rows = _settled_rows(page)
        ours = [r for r in rows if _same_filing(r, row)]
        if not _complete(rows) or len(ours) != 1 or not _unsubmitted(ours[0]) or _visible(page, "접수 되었습니다"):
            return False
        try:  # 목록을 읽는 사이에 눌렀을 수 있다. 여기부터 옮길 때까지는 클릭을 막고 다시 본다
            if page.evaluate(_HOLD_JS) in ("confirmed", "unknown") or _submitting_now(page, requests):
                return False
            page.goto(MAIN_URL)
        finally:
            page.evaluate(_FREE_JS)  # 옮기지 못했으면 사용자가 다시 누를 수 있게 둔다
        if _visible(page, "전자파일 제출하기") or _visible(page, "접수 되었습니다"):
            return False
    except Exception:
        return False
    state.setdefault("history", {}).pop(sha256, None)
    checkpoint.write(state)
    print("제출 목록이 그대로 「미제출」이라 제출하지 않은 것으로 보고, 화면을 첫 화면으로 옮긴 뒤 이력을 되돌렸습니다. "
          "다시 진행할 수 있습니다.", flush=True)
    return True


def _save_receipts(page, receipt_no: str, out_dir: Path, payment: bool | None,
                   expected: int | None = None) -> dict[str, str]:
    """신고내역 조회에서 접수번호 행의 접수증(·납부서) PDF를 저장한다. payment가 None이면 납부서 「보기」가 있을 때만 받는다.
    expected는 받아야 할 납부서 장수다(분납이면 2). 덜 받으면 payment_error에 남긴다."""
    saved = {"receipt_no": receipt_no}
    listed = _filing_history_row(page, receipt_no)
    saved["receipt"] = str(_save_report(page, listed, 0, out_dir / f"{receipt_no}.pdf"))
    if payment is None:
        payment = listed.locator("button:has-text('보기')").count() >= 2
    if payment:
        # 납부서 「보기」는 같은 행의 두 번째 보기 버튼이다(2026-10-19 신고내역 화면 확인).
        # 실패해도 신고는 이미 접수됐으므로 사유만 남긴다.
        # 분납이면 납부서 목록에 납부기한별 두 장이 있다. 모두 받는다(payment, payment_2).
        info: dict = {}
        slip = 0
        try:
            while True:
                key = "payment" if slip == 0 else f"payment_{slip + 1}"
                target = out_dir / f"{receipt_no}_납부서{'' if slip == 0 else f'_{slip + 1}'}.pdf"
                saved[key] = str(_save_report(page, listed, 1, target, slip, info))
                slip += 1
                if slip >= info.get("slips", 1):
                    break
        except Exception as exc:
            saved["payment_error"] = f"납부서 {slip + 1}번째를 받지 못했습니다: {exc}"
        # 납부서 목록이 덜 그려진 채 세면 분납 2회차를 놓치고도 성공으로 끝난다(2026-10-29). 신고 파일 기준으로 맞춘다.
        got = sum(1 for key in saved if key.startswith("payment") and key != "payment_error")
        if expected and got < expected and "payment_error" not in saved:
            saved["payment_error"] = (f"분납이라 납부서가 {expected}장이어야 하는데 {got}장만 받았습니다. "
                                      f"홈택스 신고내역에서 납부서를 확인하세요.")
    return saved


def fetch_receipts(receipt_no: str, out_dir: Path, tax: str = "증여세") -> dict[str, str]:
    """이미 접수된 신고의 접수증(·납부서)만 다시 받는다. 조회만 하므로 로그인 끊김이면 다시 로그인한다."""
    tax = tax_name(tax)

    def action():
        with checkpoint.locked(), hometax_page() as page:
            _open_menu(page, tax)
            return _save_receipts(page, receipt_no, out_dir, None)
    return _with_relogin(action)


def _wait_receipt(page, timeout: float = 60.0) -> None:
    """「접수 되었습니다」를 기다린다. 그사이 인증서 서명창(전자서명)이 뜨면 저장된 비밀번호로 서명한다.

    2026-10-19 증여세 제출에는 서명창이 없었지만, 뜨면 사람 개입 없이 넘어가도록 둔다(최대 2회)."""
    deadline = time.monotonic() + timeout
    signed = 0
    while time.monotonic() < deadline:
        if _visible(page, "접수 되었습니다"):
            return
        if signed < 2 and login_module._cert_password(page) is not None:
            loaded = credentials.load()
            if isinstance(loaded, credentials.HometaxCredentials):
                login_module._sign(
                    page,
                    loaded.cert_password,
                    source_service=loaded.cert_source,
                    vault=loaded.vault,
                    purpose="submit",
                )
            else:
                _, password = loaded
                login_module._sign(page, password, purpose="submit")
            login_module._wait_cert_closed(page)
            signed += 1
            print("STEP 전자서명", flush=True)
        time.sleep(0.5)
    raise TimeoutError("접수 완료 문구가 뜨지 않았습니다. 홈택스 신고내역 조회에서 접수 여부를 확인하세요.")


def _filing_history_row(page, receipt_no: str):
    page.get_by_text("신고내역 조회(접수증·납부서)", exact=True).filter(visible=True).first.click()
    button = page.locator("input[id*='trigger'][value='조회']:visible").first
    button.wait_for(timeout=30000)
    button.click()
    _confirm(page, "조회가 완료되었습니다")
    row = page.locator(f"tr:has-text('{receipt_no}')").first
    row.wait_for(timeout=30000)
    return row


def _report_ready(report) -> bool:
    """ClipReport가 보고서를 다 그렸는지: 진행 표시가 숨고 전체 페이지 수가 찍혀 있어야 「PDF 저장」이 듣는다(2026-10-21 실측)."""
    progress = report.locator("img.report_menu_progress")
    if progress.count() and progress.first.is_visible():
        return False
    total = report.locator("input.report_menu_pageCount_span")
    return bool(total.count()) and total.first.input_value().strip() not in ("", "0")


def _payment_list(page):
    """양도소득세 납부서 「보기」가 여는 화면 안 「납부서 목록」 팝업(2026-10-23 실측). 없으면 None."""
    layer = page.locator("div.w2popup_window:has-text('납부서 목록')").filter(visible=True)
    return layer.first if layer.count() else None


def _open_report(page, row, index: int, slip: int = 0, info: dict | None = None):
    """「보기」를 눌러 ClipReport 창을 연다. 증여세 납부서·접수증은 바로 새 창이 뜨고, 양도소득세 납부서는
    「납부서 목록」 팝업이 먼저 뜬다. 분납이면 목록에 납부기한별로 두 줄이 있어 slip번째 줄을 출력하고,
    info["slips"]에 줄 수를 남긴다(2026-10-23 실측)."""
    before = list(page.context.pages)

    def opened():
        return next((p for p in page.context.pages if p not in before), None)

    row.locator("button:has-text('보기')").nth(index).click()
    _wait_until(lambda: opened() is not None or _payment_list(page) is not None, 30, "보고서 창")
    report = opened()
    if info is not None:
        info["slips"] = 1
    if report is not None:
        return report
    layer = _payment_list(page)
    # 양도소득세 목록은 납부서 이미지, 증여세 목록은 줄마다 「보기」 버튼이다(2026-10-30 증여세 분납 실측).
    slips = layer.locator("img[alt='납부서'], tbody button:has-text('보기')")
    # 목록 틀이 먼저 뜨고 줄은 나중에 그려진다(2026-10-29 실측: 뜬 직후 0줄, 0.5초 뒤 2줄).
    # 뜬 직후에 세면 0줄을 1장으로 보고 분납 2회차 납부서를 놓친다. 줄 수가 잠깐 그대로일 때 센다.
    if info is not None:
        info["slips"] = _settled_count(slips, "납부서 목록 줄")
    with page.context.expect_page(timeout=30000) as popup:
        slips.nth(slip).click()
    report = popup.value
    try:
        layer.locator("input[value='닫기']").first.click(timeout=3000)
    except Exception:
        pass
    return report


def _save_report(page, row, index: int, target: Path, slip: int = 0, info: dict | None = None) -> Path:
    """행의 index번째 「보기」(0 접수증, 1 납부서)가 여는 ClipReport 창에서 PDF를 저장한다."""
    original = target
    suffix = 2
    while target.exists():
        target = original.with_name(f"{original.stem} ({suffix}){original.suffix}")
        suffix += 1
    for stale in page.context.pages:  # 남아 있는 보고서 창이 있으면 「보기」가 그 창을 재사용해 새 창 이벤트가 오지 않는다(2026-10-21)
        if "clipreport" in stale.url:
            stale.close()
    report = _open_report(page, row, index, slip, info)
    report.wait_for_load_state()
    report.on("dialog", lambda d: d.accept())
    # 접수증 창은 「PDF 저장」 버튼, 양도소득세 납부서 창은 「저장」 → 파일형식 선택 창이다(2026-10-23 실측).
    save = report.locator("button[title='PDF 저장'], button[title='저장']").first
    save.wait_for(timeout=30000)
    pick_format = save.get_attribute("title") == "저장"
    try:
        _wait_until(lambda: _report_ready(report), 60, "보고서 그리기")
    except TimeoutError:
        pass  # 그래도 한 번 눌러 본다
    download = None
    for attempt in range(2):  # 다 그려지기 전에 누르면 아무 일도 없어 한 번 더 누른다
        try:
            if pick_format:
                save.click()
                kind = report.locator("select[title='파일형식']").first
                kind.wait_for(timeout=10000)
                pdf = next(o.get_attribute("value") for o in kind.locator("option").all() if "PDF" in o.inner_text())
                kind.select_option(pdf)
                with report.expect_download(timeout=30000) as waiting:
                    report.locator("button.report_view_button:visible").filter(has_text="저장").last.click()
            else:
                with report.expect_download(timeout=30000) as waiting:
                    save.click()
            download = waiting.value
            break
        except Exception:
            if attempt:
                raise
    download.save_as(str(target))
    download.delete()
    report.close()
    return target


def main(argv: list[str]) -> int:
    """마지막 줄에 `RESULT {json}`을 낸다(신고 창이 읽는다). 실패는 `ERROR 사유`."""
    sys.stdout.reconfigure(encoding="utf-8")
    command = argv[0] if argv and argv[0].isalpha() else "help"
    with runlog.recording(command) as log:
        return _main(argv, log)


def _owner(filing: Path) -> str:
    """접수증·납부서 이름의 성명과 견줄 신고인 성명. 읽지 못하는 세목(상속세)은 빈 문자열(성명은 보지 않는다)."""
    from .batch import taxpayer_name
    try:
        return taxpayer_name(filing)
    except (OSError, ValueError):
        return ""


def _main(argv: list[str], log: Path | None) -> int:
    filing, tax = None, ""
    try:
        if len(argv) == 2 and argv[0] == "login":  # 로그인하고 그 세목의 파일변환신고 화면까지 연다
            tax = tax_name(argv[1])
            _open_conversion_logged_in(tax)
            print(f"{tax} 파일변환신고 화면을 열었습니다.")
            print("RESULT {}")
            return 0
        if len(argv) == 3 and argv[0] in ("validate", "prepare"):
            tax, filing = tax_name(argv[1]), Path(argv[2])
            rows = (prepare if argv[0] == "prepare" else validate)(tax, filing)
            for row in rows:
                print(f"{row.name} {row.period} {row.form} {row.status} 과세표준 {row.tax_base:,} 납부세액 {row.payable:,}")
            print("RESULT " + json.dumps({"rows": [_public(row) for row in rows]}, ensure_ascii=False))
            return 0
        if len(argv) == 2 and argv[0] == "release":  # 사용자가 홈택스에서 확인한 뒤 고른 경우에만(신고 창이 묻는다)
            print(checkpoint.release(checkpoint.digest(Path(argv[1]))))
            print("RESULT {}")
            return 0
        auto_submit = "--auto-submit" in argv  # 명시적으로 고를 때만 프로그램이 제출 단추를 누른다
        argv = [a for a in argv if a != "--auto-submit"]
        cert_checked = False
        if len(argv) in (3, 4) and argv[0] == "run":  # 화면의 「신고 진행」: 로그인부터 파일명 변경까지 한 번에
            tax, filing = tax_name(argv[1]), Path(argv[2])
            out_dir = Path(argv[3]) if len(argv) == 4 else filing.parent  # 저장 폴더를 주지 않으면 신고 파일 폴더
            for row in prepare(tax, filing):
                print(f"{row.name} {row.period} {row.form} 과세표준 {row.tax_base:,} 납부세액 {row.payable:,}", flush=True)
            print(certificate.confirm_before_submit("홈택스"), flush=True)  # 첫 실제 제출 전 인증서 확인(2026-12-18)
            cert_checked = True
            if auto_submit:
                argv = ["submit", str(filing), str(out_dir)]
            else:
                saved = wait_for_user_submit(filing, out_dir)
                argv = ["saved"]
        if len(argv) in (3, 4) and argv[0] == "receipt":  # 이미 접수된 건의 접수증(·납부서)만 다시 받기
            tax = tax_name(argv[3]) if len(argv) == 4 else "증여세"
            saved = fetch_receipts(argv[1], Path(argv[2]), tax)
            argv = ["saved"]
        elif len(argv) == 3 and argv[0] == "submit":
            filing = Path(argv[1])
            if not cert_checked:  # run --auto-submit은 위에서 이미 확인했다
                print(certificate.confirm_before_submit("홈택스"), flush=True)
            form = filing.read_bytes()[2:7].decode("ascii", "replace")
            tax = next((name for name, (_, code) in TAXES.items() if code and form.startswith(code)), "")
            saved = submit(filing, Path(argv[2]))
        if argv[:1] in (["saved"], ["submit"]):
            doubtful: set[str] = set()
            problems = rename_outputs(saved, _owner(filing) if filing is not None else "", doubtful)
            received.record(saved, doubtful)  # 양도석사가 사건에서 열 수 있게 위치를 적는다. 실패해도 결과는 그대로다
            if problems:  # 접수는 끝났다. 완료로 넘기지 않고 빠진 것을 결과에 남긴다(docs/handoff-renamer.md)
                saved["rename_error"] = " / ".join(problems) + " " + rename_hint(tax)
            if "payment_error" in saved:
                print(saved["payment_error"])
            print("RESULT " + json.dumps(saved, ensure_ascii=False))
            return 0
    except credentials.NeedLoginError as exc:
        runlog.exception()
        if log is not None:
            print(f"실행 기록: {log}")
        print(f"NEED_LOGIN {exc.item_ref}")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return credentials.EXIT_NEED_LOGIN
    except submit_guard.SubmitBlocked as exc:  # 제출 계열 잠금·인증서 확인 거절: 누르지 않고 멈췄다
        runlog.exception()
        print(f"SUBMIT_BLOCKED {exc}")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return 1
    except checkpoint.NeedsCheck as exc:
        runlog.exception()
        print(f"{checkpoint.NEEDS_CHECK} 홈택스")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return 1
    except (credentials.AuthBlockedCredentialError, credentials.AuthRejectedError) as exc:
        runlog.exception()
        if log is not None:
            print(f"실행 기록: {log}")
        print(f"AUTH_BLOCKED {exc.item_ref}")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return credentials.EXIT_AUTH_BLOCKED
    except Exception as exc:  # 화면에 사유를 그대로 보인다(비밀 원문은 마스킹)
        runlog.exception()  # 멈춘 줄은 기록 파일의 추적에 남긴다(2026-10-27)
        if log is not None:
            print(f"실행 기록: {log}")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("hometax.conversion", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
