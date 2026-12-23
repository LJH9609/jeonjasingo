"""홈택스 수임동의 신청: 사업자가 아닌 개인 고객의 등록 요청 → 신청서 입력·서류 3개 첨부(결정 0029).

「홈택스 수임동의 신청」 창(submit_ui/engagement.py)이 부른다.

  py -m hometax.engagement run               # 신청 내용은 표준 입력(JSON)으로만 받는다
  py -m hometax.engagement release <키>      # 「결과 모름」 풀기(사용자가 홈택스에서 접수되지 않은 것을 확인한 뒤에만)
  py -m hometax.engagement accepted <키>     # 「결과 모름」을 접수됨으로 적기(사용자가 홈택스에서 접수된 것을 확인한 뒤에만)

- 등록 요청 단추와 「신청하기」는 사용자가 Chrome에서 직접 누른다. 프로그램은 누른 뒤의 결과만 읽는다.
- 기존 수임을 해지하고 등록하는 신청서(REPLACE)는 사용자가 고른 경우에만 연다.
- 주민등록번호는 표준 입력으로 받아 메모리에서만 쓴다. 명령 인수·기록·화면 캡처(runlog.snapshot)에 남기지 않는다.
- 화면 이름은 실제 홈택스에서 확인하지 못했다(미실측). 모두 「미실측 화면 요소」 묶음에 두고, 하나로 찾지 못하면
  누르지 않고 멈춘다. 첫 실제 신청 때 확인해 날짜와 함께 고친다.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

import submit_guard
from submit_guard import certificate, playwright_lock

from . import checkpoint, credentials, popups, runlog
from . import conversion as c
from . import login as login_module
from .browser import MAIN_URL, hometax_page

NEW, REPLACE = "new", "replace"  # 신규 수임 신청서 / 기존 수임 해지 후 등록 신청서
ACCEPTED, REJECTED, UNKNOWN = "accepted", "rejected", "unknown"
CHOICE = "needs_choice"  # 기존 수임이 있어 사용자가 정해야 한다
USER_STEP = "STEP 사용자 대기"  # 창이 이 글자로 「취소」를 정상 종료 길로 보낸다

# ---- 미실측 화면 요소(2026-12-23) -------------------------------------------------------------
# 다른 사무소 자료의 화면 순서만 참고했고 실제 홈택스에서 본 적이 없다. 실측하면 여기만 고친다.
_FORM = ("https://hometax.go.kr/websquare/websquare.html?w2xPath=/ui/pp/index_pp.xml"
         "&tmIdx=06&tm2lIdx=0612000000&tm3lIdx={}")
FORM_URLS = {NEW: _FORM.format("0612080000"), REPLACE: _FORM.format("0612100000")}
REGISTER_URL = ""  # 등록 요청 화면의 주소는 모른다. 비어 있으면 사용자가 메뉴로 연다
REGISTER_ACTION = "ATEABHAA001C01"  # 등록 요청이 보내는 요청 이름
APPLY_ACTION = "ATEABHAA001C04"  # 「신청하기」가 보내는 요청 이름
EXISTING_CODE = "ETECMZ0010"  # 신규 신청서가 기존 수임 때문에 거절될 때의 코드
NEW_TITLE = re.compile(r"신규\s*수임")  # 신규 신청서의 제목에 있어야 하는 글자. 없으면 입력하지 않는다
CANCEL_WORD = "해지"  # 신규 신청서 화면에 이 글자가 보이면 입력하지 않는다
MENU_CODES = ("tmIdx", "tm2lIdx", "tm3lIdx")  # 주소에서 메뉴를 가리키는 값(REGISTER_URL을 채울 때 쓴다)
# 칸·단추마다 찾는 방법들. 모든 방법이 찾은 것을 합쳐 보이는 것이 정확히 하나일 때만 쓴다.
ELEMENTS = {
    "비사업자 선택": (lambda p: p.get_by_role("radio", name="비사업자", exact=True),),
    "등록 성명": (lambda p: p.get_by_role("textbox", name="성명", exact=True),
              lambda p: p.locator("input[title*='성명']")),
    "등록 주민등록번호 앞자리": (lambda p: p.locator("input[title*='주민등록번호'][title*='앞']"),
                      lambda p: p.get_by_role("textbox", name="주민등록번호", exact=True)),
    "등록 주민등록번호 뒷자리": (lambda p: p.locator("input[title*='주민등록번호'][title*='뒷']"),),
    "의뢰인 주민등록번호 앞자리": (lambda p: p.get_by_role("textbox", name="의뢰인 주민등록번호", exact=True),
                       lambda p: p.locator("input[title='의뢰인 주민등록번호']")),
    "의뢰인 주민등록번호 뒷자리": (lambda p: p.locator("input[title*='의뢰인 주민등록번호 뒷자리']"),
                       lambda p: p.get_by_role("textbox", name="의뢰인 주민등록번호 뒷자리")),
    "의뢰인 성명": (lambda p: p.get_by_role("textbox", name="의뢰인 성명"),
               lambda p: p.locator("input[title*='의뢰인 성명']")),
    "의뢰인 확인 단추": (lambda p: p.get_by_role("button", name="확인", exact=True),),
}
REGISTER_FIELDS = ("등록 주민등록번호 앞자리", "등록 주민등록번호 뒷자리", "등록 성명")
FORM_FIELDS = ("의뢰인 주민등록번호 앞자리", "의뢰인 주민등록번호 뒷자리", "의뢰인 성명")
FILE_ROWS = "tr:has(button:text-is('파일선택')), tr:has(input[value='파일선택'])"
FILE_BUTTON = "button:text-is('파일선택'), input[value='파일선택']"
SECURITY_TEXTS = ("보안문자", "자동입력 방지", "자동입력방지", "추가 인증", "추가인증")
SECURITY_URL = "servicecheck"
# ------------------------------------------------------------------------------------------------

SCREEN_WAIT = 30.0  # 화면·칸이 뜨기를 기다리는 초
MENU_WAIT = 600.0  # 사용자가 등록 요청 화면을 열기를 기다리는 초
USER_WAIT = 1800.0  # 사용자가 단추를 누르기를 기다리는 초
REPLY_WAIT = 90.0  # 요청이 나간 뒤 결과를 기다리는 초
NOTICE_WAIT = 5.0  # 응답 뒤 화면 알림을 기다리는 초
UPLOAD_WAIT = 60.0
CHECK_WAIT = 1.0  # 의뢰인 「확인」 뒤 알림이 뜨는지 보는 초
KEY_DELAY = 40  # 보안 입력칸에 한 글자씩 넣는 간격(밀리초)

CUSTOMER_ID, CONSENT, AGENT_ID = "고객 신분증", "수임동의서", "세무대리인 신분증"
SLOTS = (CUSTOMER_ID, CONSENT, AGENT_ID)
_MAGIC = {".pdf": b"%PDF-", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff", ".png": b"\x89PNG\r\n\x1a\n"}

CHECK_TEXT = ("다시 신청하지 말고 홈택스에서 수임 신청 내역을 확인하세요. 확인한 뒤 신청 창에서 "
              "접수됐는지 아닌지를 고르면 이어서 할 수 있습니다.")
CONSENT_TEXT = "접수는 고객의 동의가 끝났다는 뜻이 아닙니다. 동의 완료 여부는 홈택스에서 따로 확인하세요."
REPLACE_TEXT = ("이 고객에게 이미 다른 수임이 있는 것으로 보입니다. 이어서 하려면 기존 수임을 해지하고 등록하는 신청서를 "
                "내야 하며, 다른 세무사의 수임이 해지될 수 있습니다. 고객과 확인한 뒤 정하세요.")


class ScreenChanged(RuntimeError):
    """화면에서 칸이나 단추를 하나로 찾지 못했다. 누르지 않고 멈춘 상태다."""


@dataclass(frozen=True)
class Answer:
    outcome: str
    message: str = ""
    existing: bool = False  # 기존 수임이 있다는 답
    replied: bool = False  # 화면 알림이 아니라 요청의 응답으로 안 결과


@dataclass(frozen=True)
class Request:
    name: str
    rrn: str = field(repr=False)
    files: dict[str, Path] = field(repr=False)
    registered: bool = False  # 등록 요청은 사용자가 이미 마쳤다(신청서부터)
    replace: bool = False  # 사용자가 기존 수임 해지 후 등록을 골랐다


# ---- 입력 검사(로그인 전) ----

def check_person(name: str, rrn: str) -> tuple[str, str]:
    """성명과 주민등록번호(숫자 13자리)를 정리해 돌려준다. 오류 글에 번호를 넣지 않는다."""
    name, digits = " ".join(name.split()), re.sub(r"[\s-]", "", rrn)
    if not name:
        raise ValueError("고객 성명을 입력하세요.")
    if not re.fullmatch(r"[0-9]{6}[1-8][0-9]{6}", digits):
        raise ValueError("주민등록번호 13자리를 확인하세요.")
    century = 1900 if digits[6] in "1256" else 2000
    try:
        dt.date(century + int(digits[:2]), int(digits[2:4]), int(digits[4:6]))
    except ValueError:
        raise ValueError("주민등록번호의 생년월일을 확인하세요.") from None
    return name, digits


def check_files(files: dict[str, Path]) -> None:
    """서류 3개가 있고, 비어 있지 않고, 확장자와 실제 내용이 맞고, 서로 다른 파일인지 본다. 파일 이름은 알리지 않는다."""
    digests = {}
    for slot in SLOTS:
        path = files.get(slot)
        if path is None or not path.is_file():
            raise ValueError(f"{slot} 파일이 없습니다. 파일을 다시 고르세요.")
        magic = _MAGIC.get(path.suffix.lower())
        if magic is None:
            raise ValueError(f"{slot}: PDF·JPG·PNG 파일만 쓸 수 있습니다.")
        if path.stat().st_size == 0:
            raise ValueError(f"{slot} 파일이 비어 있습니다.")
        with path.open("rb") as handle:
            if not handle.read(len(magic)) == magic:
                raise ValueError(f"{slot}: 파일 내용이 확장자({path.suffix.lower()})와 다릅니다.")
        same = digests.setdefault(checkpoint.digest(path), slot)
        if same != slot:
            raise ValueError(f"{same}과 {slot}에 같은 파일을 골랐습니다.")


def parse_request(raw: bytes) -> Request:
    try:
        data = json.loads(raw.decode("utf-8"))
        name, rrn = str(data["name"]), str(data["rrn"])
        files = {slot: Path(str(data["files"][slot])) for slot in SLOTS}
    except (ValueError, KeyError, TypeError):
        raise ValueError("신청 내용을 읽지 못했습니다. 「홈택스 수임동의 신청」 창에서 실행하세요.") from None
    name, rrn = check_person(name, rrn)
    # 기록·오류·예외 추적에 나올 수 있는 모양을 모두 가리개에 등록한다
    for secret in (rrn, f"{rrn[:6]}-{rrn[6:]}", rrn[:6], rrn[6:]):
        credentials.register_secret(secret)
    check_files(files)
    return Request(name, rrn, files, data.get("registered") is True, data.get("replace") is True)


# ---- 이력. 주민등록번호는 담지 않는다(수임동의서 파일의 지문과 성명으로 찾는다) ----

REGISTERING, REGISTERED, APPLYING, DONE = "registering", "registered", "applying", "accepted"


def _store() -> Path:
    return checkpoint.root() / "engagement.json"


def read_store() -> dict:
    path = _store()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write_store(state: dict) -> None:
    path = _store()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
        json.dump(state, temporary, ensure_ascii=False)
        name = temporary.name
    os.replace(name, path)


def remembered_agent_id() -> str:
    """기억해 둔 세무대리인 신분증의 위치(파일 내용은 저장하지 않는다). 없거나 못 읽으면 빈 글자."""
    try:
        return str(read_store().get("agent_id", ""))
    except (OSError, ValueError, AttributeError):
        return ""


class History:
    """이번 신청 한 건의 진행 상태. 사용자가 누를 수 있게 되기 직전에 「누르는 중」으로 적어, 중간에 끝나도 다시 내지 않는다."""

    def __init__(self, req: Request) -> None:
        self.key = checkpoint.digest(req.files[CONSENT])
        self.name = req.name
        self.state = read_store()
        self.state["agent_id"] = str(req.files[AGENT_ID])
        _write_store(self.state)

    @property
    def entries(self) -> dict:
        return self.state.setdefault("history", {})

    def entry(self) -> dict:
        return self.entries.get(self.key, {})

    def unsettled(self) -> str:
        """결과를 모르는 기록의 키(이번 수임동의서 먼저). 다시 스캔해도 놓치지 않게 같은 성명도 본다."""
        waiting = [key for key, entry in self.entries.items() if entry.get("status") in (REGISTERING, APPLYING)]
        same = [key for key in waiting if self.entries[key].get("name") == self.name]
        return self.key if self.key in waiting else next(iter(same), "")

    def put(self, status: str, existing: bool = False) -> None:
        self.entries[self.key] = {"status": status, "existing": existing, "name": self.name,
                                  "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        _write_store(self.state)

    def drop(self) -> None:
        self.entries.pop(self.key, None)
        _write_store(self.state)


def settle(key: str, accepted: bool) -> dict:
    """사용자가 홈택스에서 확인한 결과를 「결과 모름」 기록에 적는다. 창에서 사용자가 고른 경우에만 부른다.

    미접수면 그 단계 하나만 되돌린다. 접수됨이면 등록 요청은 신청서부터, 신청서는 접수됨으로 적는다."""
    with checkpoint.locked():
        state = read_store()
        entry = state.get("history", {}).get(key, {})
        status = entry.get("status")
        if status not in (REGISTERING, APPLYING):
            raise RuntimeError("「결과 모름」으로 남은 신청이 아닙니다. 풀 것이 없습니다.")
        done = accepted and status == APPLYING
        if status == REGISTERING and not accepted:
            state["history"].pop(key)
        else:
            entry["status"] = DONE if done else REGISTERED
        _write_store(state)
    if done:
        message = f"접수됨으로 적었습니다. {CONSENT_TEXT}"
    elif accepted:
        message = "등록 요청을 접수됨으로 적었습니다. 다시 진행하면 신청서부터 시작합니다."
    else:
        message = "「결과 모름」을 풀었습니다. 다시 진행할 수 있습니다."
    return {"status": "settled", "done": done, "message": message}


# ---- 결과 판정 ----

def _flat(text: str) -> str:
    return "".join(text.split())


def judge_register(text: str, result: str = "") -> Answer:
    """등록 요청의 답. 아는 문구나 명시된 거절이 아니면 모두 「알 수 없음」이다."""
    flat = _flat(text)
    if "유효자료가없" in flat:
        return Answer(REJECTED, "성명·주민등록번호가 홈택스 자료와 맞지 않습니다.")
    if "다른세무대리인에게" in flat:
        return Answer(REJECTED, "다른 세무대리인에게 수임되어 있어 등록 요청이 거절됐습니다.")
    if "타소득포함으로수임처리된내역" in flat:
        return Answer(ACCEPTED, existing=True)
    if result != "F" and re.search(r"등록이완료되었습니다|이미등록되어있습니다|기존자료의수정은", flat):
        return Answer(ACCEPTED)
    return Answer(REJECTED if result == "F" else UNKNOWN)


def judge_apply(text: str, result: str = "", code: str = "") -> Answer:
    """「신청하기」의 답."""
    flat = _flat(text)
    refused = re.search(r"(신청|접수)(할수없|이거절|가거절|에실패|이실패|되지않)", flat)
    if code == EXISTING_CODE or (result == "F" and re.search(r"기존.{0,20}수임", flat)):
        return Answer(REJECTED, existing=True)
    if result == "F":
        return Answer(REJECTED)
    if result == "S":
        return Answer(UNKNOWN if refused else ACCEPTED)
    if refused:
        return Answer(REJECTED)
    return Answer(ACCEPTED if re.search(r"(신청|접수)(이|가)?(정상적으로|정상)?(완료|접수)?되었습니다", flat) else UNKNOWN)


def judge_reply(body: str, judge) -> Answer:
    """요청의 응답 본문(JSON)을 판정한다. 읽지 못하면 「알 수 없음」."""
    try:
        reply = json.loads(body)
        message = reply["resultMsg"]
        result, code = str(message.get("result") or ""), str(message.get("code") or "")
        shown = str(message.get("msg") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return Answer(UNKNOWN)
    text = json.dumps(reply, ensure_ascii=False)  # 한글이 \uXXXX로 와도 문구를 알아보게 푼 글자로 본다
    answer = judge(text, result, code) if judge is judge_apply else judge(text, result)
    return Answer(answer.outcome, answer.message or _safe(shown), answer.existing, replied=True)


def _safe(text: str) -> str:
    return runlog.mask_screen_text(text)[:200]


# ---- 화면 ----

class Watch:
    """화면이 보내는 요청·알림·새 창을 지켜본다. 요청 내용(주민등록번호가 든다)은 읽지 않고 주소와 응답만 본다."""

    def __init__(self, page) -> None:
        self.page, self.action = page, ""
        self.user_turn = False  # 사용자가 신청 단추를 누르는 차례(요청과 응답을 본다)
        self.hands_off = False  # 사용자가 화면을 쓰는 동안의 브라우저 알림은 건드리지 않는다
        self.dialogs: list[str] = []
        self.windows: list = []
        self.sent_at = 0.0
        self.posts = 0  # 홈택스로 나간 모든 요청
        self.sends = 0  # 그 가운데 등록·신청 요청
        self.responses: list = []
        self.leaving = self.left = False
        self._handlers = (("dialog", self._dialog), ("popup", self.windows.append), ("request", self._request),
                          ("response", self._response), ("framenavigated", self._navigated))

    def __enter__(self) -> Watch:
        for event, handler in self._handlers:
            self.page.on(event, handler)
        return self

    def __exit__(self, *_exc) -> None:
        for event, handler in self._handlers:
            self.page.remove_listener(event, handler)

    def _dialog(self, dialog) -> None:
        self.dialogs.append(dialog.message)
        if not self.hands_off:
            dialog.dismiss()  # 입력 중에 뜬 처음 보는 알림: 승낙하지 않고 닫은 뒤 stop_if_unexpected가 멈춘다

    def _request(self, request) -> None:
        if not self.user_turn or self.left or request.method != "POST":
            return
        if (urllib.parse.urlsplit(request.url).hostname or "").endswith("hometax.go.kr"):
            self.posts += 1
            if self.action in request.url:
                self.sends += 1
                self.sent_at = self.sent_at or time.monotonic()

    def _response(self, response) -> None:
        if self.user_turn and self.action in response.url:
            self.responses.append(response)

    def _navigated(self, frame) -> None:
        if self.leaving and frame == self.page.main_frame:
            self.left = True

    def begin_user_turn(self, action: str) -> None:
        self.action, self.user_turn, self.hands_off = action, True, True

    def end_browsing(self) -> None:
        """사용자가 메뉴를 여는 동안 생긴 알림·새 창은 사용자가 다룬 것이므로 잊는다."""
        self.hands_off = False
        self.dialogs.clear()
        self.windows.clear()


def _matches(page, name: str):
    """모든 방법이 찾은 것을 합친, 보이는 요소들(같은 요소는 한 번)."""
    first, *rest = (how(page) for how in ELEMENTS[name])
    for other in rest:
        first = first.or_(other)
    return first.filter(visible=True)


def _find(page, name: str):
    """보이는 것이 정확히 하나인 요소. 없거나, 어느 방법으로든 둘 이상이면 None."""
    found = _matches(page, name)
    return found if found.count() == 1 else None


def _need(page, watch: Watch, names: tuple[str, ...], timeout: float | None = None) -> list:
    """names가 모두 하나씩 보일 때까지 기다려 돌려준다. 하나라도 못 찾으면 ScreenChanged(누르지 않음)."""
    deadline = time.monotonic() + (SCREEN_WAIT if timeout is None else timeout)
    while True:
        c._raise_if_login_page(page)
        stop_if_unexpected(page, watch)
        found = {name: _find(page, name) for name in names}
        if all(found.values()):
            return list(found.values())
        if time.monotonic() >= deadline:
            missing = ", ".join(name for name, target in found.items() if target is None)
            raise ScreenChanged(f"화면에서 다음을 하나로 찾지 못해 누르지 않고 멈췄습니다: {missing}. "
                                "홈택스 화면이 프로그램이 아는 모양과 다릅니다.")
        page.wait_for_timeout(300)


def stop_if_unexpected(page, watch: Watch) -> None:
    """처음 보는 알림·새 창·보안문자·추가 인증이 있으면 멈춘다. 닫거나 우회하지 않는다."""
    messages = [*watch.dialogs, *login_module._unknown_notices(page)]
    if messages:
        raise RuntimeError(f"처음 보는 알림이 떠서 멈췄습니다: 「{_safe(' / '.join(messages))}」 Chrome 화면을 확인하세요.")
    if any(not window.is_closed() for window in watch.windows):
        raise RuntimeError("처음 보는 새 창이 떠서 멈췄습니다. Chrome에서 새 창을 확인하세요.")
    if login_module._cert_password(page) is not None:
        raise RuntimeError("인증서 창이 떠서 멈췄습니다. Chrome 화면을 확인하세요.")
    if SECURITY_URL in page.url.lower() or any(c._visible(page, text) for text in SECURITY_TEXTS):
        raise RuntimeError("홈택스가 보안문자나 추가 인증을 요구해 멈췄습니다. Chrome에서 직접 처리한 뒤 다시 실행하세요.")


def _press(target, check: bool = False) -> None:
    """프로그램이 단추를 누르는 유일한 길. 공통 제출 잠금에 더해 신청·등록·해지 단추를 막는다(사용자 확인으로도 풀지 않는다)."""
    label, _box = playwright_lock._read(target, 5000)
    if re.search("신청|등록|해지", re.sub("(주민|사업자)등록번호", "", _flat(label))):
        raise submit_guard.SubmitBlocked("신청·등록·해지 단추는 프로그램이 누르지 않습니다. 사용자가 Chrome에서 직접 누르세요.")
    target.check(timeout=5000) if check else target.click(timeout=5000)


def _fill_person(fields: list, req: Request) -> None:
    """앞자리·뒷자리·성명 칸을 채우고 들어간 값을 확인한다. 뒷자리는 보안 입력칸일 수 있어 자리 수만 본다."""
    front, back, name = fields
    for target, value in ((front, req.rrn[:6]), (back, req.rrn[6:])):
        target.click()
        target.fill("")
        target.press_sequentially(value, delay=KEY_DELAY)
    name.fill(req.name)
    if front.input_value() != req.rrn[:6] or len(back.input_value()) != 7 or name.input_value() != req.name:
        raise ScreenChanged("입력한 성명·주민등록번호가 화면 칸에 그대로 들어가지 않아 멈췄습니다.")


def _clear_person(page, watch: Watch) -> None:
    """화면에 남은 주민등록번호를 지운다. 브라우저 알림이 떠 있을 수 있으면 화면이 답하지 않으므로 건드리지 않는다."""
    if watch.dialogs and watch.user_turn:
        return
    try:
        for name in (*REGISTER_FIELDS[:2], *FORM_FIELDS[:2]):
            for target in _matches(page, name).all():
                target.fill("", timeout=1000)
    except Exception:
        pass


def _slot_of(label: str) -> str:
    flat = _flat(label)
    if "신분증" in flat:
        return AGENT_ID if re.search("세무대리인|세무사", flat) else CUSTOMER_ID
    return CONSENT if "동의서" in flat else ""


def _attach(page, watch: Watch, files: dict[str, Path]) -> None:
    """「파일선택」 줄 3개를 줄 이름으로 서류와 짝지은 뒤 올린다. 짝이 맞지 않으면 하나도 올리지 않는다."""
    rows = page.locator(FILE_ROWS).filter(visible=True)
    deadline = time.monotonic() + SCREEN_WAIT
    while rows.count() < len(SLOTS) and time.monotonic() < deadline:
        stop_if_unexpected(page, watch)
        page.wait_for_timeout(300)
    slots = [_slot_of(text) for text in rows.all_inner_texts()]
    if sorted(slots) != sorted(SLOTS):
        raise ScreenChanged("첨부 칸 3개(고객 신분증·수임동의서·세무대리인 신분증)를 알아보지 못해 올리지 않고 멈췄습니다.")
    for index, slot in enumerate(slots):
        button = rows.nth(index).locator(FILE_BUTTON).filter(visible=True)
        if button.count() != 1:
            raise ScreenChanged(f"{slot}의 「파일선택」 단추를 하나로 찾지 못해 멈췄습니다.")
        with page.expect_file_chooser(timeout=15000) as chooser:
            _press(button)
        chooser.value.set_files(str(files[slot]))
        expected = unicodedata.normalize("NFC", files[slot].name)
        deadline = time.monotonic() + UPLOAD_WAIT
        while True:
            stop_if_unexpected(page, watch)
            shown = rows.nth(index).inner_text() if rows.count() == len(SLOTS) else ""
            if expected in unicodedata.normalize("NFC", shown):
                break
            if time.monotonic() >= deadline:
                raise ScreenChanged(f"{slot}이 올라간 것을 화면에서 확인하지 못해 멈췄습니다.")
            page.wait_for_timeout(300)
        print(f"  첨부: {slot}", flush=True)


# ---- 사용자가 누르기를 기다림 ----

class NotPressed(RuntimeError):
    """사용자가 누르지 않은 것이 확실하다(요청이 나가지 않았고 화면도 첫 화면으로 옮겼다)."""


def _screen_text(page, watch: Watch) -> str:
    return " / ".join([*watch.dialogs, *popups.visible_messages(page)])


def _read_result(page, watch: Watch, judge) -> Answer | None:
    """지금까지 보인 결과. 아직이면 None."""
    text = _screen_text(page, watch)
    screen = judge(text) if text else Answer(UNKNOWN)
    if watch.responses:
        reply = judge_reply(watch.responses[-1].text(), judge)
        if reply.outcome == UNKNOWN:
            if screen.outcome == UNKNOWN and time.monotonic() - watch.sent_at < NOTICE_WAIT:
                return None  # 응답을 읽지 못했으면 화면 알림이 뜨기를 잠깐 더 기다린다
            return Answer(screen.outcome, screen.message or _safe(text), screen.existing)
        if screen.outcome not in (UNKNOWN, reply.outcome):
            return Answer(UNKNOWN, "응답과 화면 알림이 서로 다릅니다.")
        return reply
    if screen.outcome == REJECTED and watch.sends and time.monotonic() - watch.sent_at < REPLY_WAIT:
        return None  # 요청이 나갔으면 화면 알림만으로 거절로 정하지 않고 응답을 기다린다
    if screen.outcome != UNKNOWN:
        return Answer(screen.outcome, screen.message or _safe(text), screen.existing)
    if watch.sent_at and time.monotonic() - watch.sent_at > REPLY_WAIT:
        return Answer(UNKNOWN, "요청은 나갔는데 결과를 받지 못했습니다.")
    return None


def _leave(page, watch: Watch) -> bool:
    """채워진 화면을 첫 화면으로 옮겨 뒤늦게 누르지 못하게 한다. 옮겨진 것을 확인하면 True."""
    watch.leaving = True
    page.goto(MAIN_URL, wait_until="domcontentloaded")
    return watch.left


def _untouched(page, watch: Watch) -> bool:
    """사용자가 누르지 않은 것이 확실한가. 화면을 옮겨 뒤늦게 누르는 일도 막는다."""
    if watch.posts or watch.dialogs or popups.visible_messages(page) or login_module._cert_password(page) is not None:
        return False
    return _leave(page, watch) and not watch.posts


def _confirm_rejection(page, watch: Watch, answer: Answer) -> Answer:
    """거절로 끝내기 전에 화면을 옮긴다. 채워진 신청서가 남으면 사용자가 이어서 눌러 프로그램 모르게 접수될 수 있다.

    거절이 확실한 것은 둘뿐이다: 요청 한 번에 거절 응답이 왔거나, 요청이 하나도 나가지 않고 화면이 거절했다."""
    left = _leave(page, watch)
    certain = watch.sends == 1 if answer.replied else not watch.posts
    if left and certain:
        return answer
    return Answer(UNKNOWN, "화면에는 거절로 보이지만 신청이 나갔을 수 있습니다.")


def wait_for_user(page, watch: Watch, judge, what: str) -> Answer:
    """사용자가 직접 누르기를 기다려 결과를 돌려준다. 누르지 않은 것이 확실하면 NotPressed, 모르면 UNKNOWN.

    여기서 나는 오류(Chrome이 닫힘 등)는 모두 「알 수 없음」이다. 사용자가 이미 눌렀을 수 있다."""
    try:
        deadline = time.monotonic() + USER_WAIT
        while True:
            page.wait_for_timeout(500)
            answer = _read_result(page, watch, judge)
            if answer is not None:
                if not watch.responses and watch.sent_at:  # 화면 알림이 먼저 보였다. 응답도 잠깐 기다려 견준다
                    page.wait_for_timeout(2000)
                    answer = _read_result(page, watch, judge) or answer
                return _confirm_rejection(page, watch, answer) if answer.outcome == REJECTED else answer
            cancelled = checkpoint.cancel_requested()
            if cancelled or time.monotonic() >= deadline:
                if _untouched(page, watch):
                    raise NotPressed(("취소했습니다. " if cancelled else "기다리는 시간이 지났습니다. ")
                                     + f"{what} 전이라 신청하지 않았습니다. 다시 진행할 수 있습니다.")
                return Answer(UNKNOWN, "단추를 눌렀는지 확인하지 못했습니다.")
    except NotPressed:
        raise
    except Exception as exc:
        runlog.exception()
        return Answer(UNKNOWN, f"기다리는 중 Chrome 화면을 읽지 못했습니다({type(exc).__name__}).")


# ---- 두 단계 ----

def _register(req: Request, history: History) -> Answer:
    with hometax_page() as page, Watch(page) as watch:
        print("STEP 등록 요청 화면", flush=True)
        page.goto(REGISTER_URL or MAIN_URL)
        popups.handle(page)
        c._raise_if_login_page(page)
        if not REGISTER_URL:
            print(f"{USER_STEP}: Chrome에서 세무대리인의 수임납세자 등록 화면을 여세요. 열리면 고객 정보를 채웁니다.", flush=True)
            watch.hands_off = True
            _wait_register_screen(page)
            watch.end_browsing()
            print(f"STEP 등록 요청 화면 확인(메뉴 코드 {_menu_codes(page.url)})", flush=True)
        try:
            person = _need(page, watch, ("비사업자 선택",))[0]
            _press(person, check=True)
            _fill_person(_need(page, watch, REGISTER_FIELDS), req)
            stop_if_unexpected(page, watch)
            history.put(REGISTERING)
            watch.begin_user_turn(REGISTER_ACTION)
            print(f"{USER_STEP}: Chrome에서 고객 정보와 남은 칸(수임일·정보제공 범위 등)을 확인하고 등록 단추를 직접 누르세요.",
                  flush=True)
            return wait_for_user(page, watch, judge_register, "등록 단추를 누르기")
        finally:
            _clear_person(page, watch)


def _menu_codes(url: str) -> str:
    """주소에서 메뉴 코드만 꺼낸다. 그 밖의 주소는 개인정보가 들 수 있어 돌려주지 않는다."""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    found = [(name, query.get(name, [""])[0]) for name in MENU_CODES]
    return " ".join(f"{name}={value}" for name, value in found if re.fullmatch(r"[0-9]{2}|[0-9]{10}", value)) or "없음"


def _wait_register_screen(page) -> None:
    deadline = time.monotonic() + MENU_WAIT
    while _find(page, "비사업자 선택") is None:
        if checkpoint.cancel_requested():
            raise NotPressed("취소했습니다. 신청하지 않았습니다.")
        if time.monotonic() >= deadline:
            raise ScreenChanged("등록 화면을 알아보지 못했습니다. 아무것도 누르지 않았습니다. 등록 요청을 홈택스에서 직접 마쳤으면 "
                                "「등록 요청은 이미 마쳤음」을 고르고 다시 진행하세요.")
        page.wait_for_timeout(500)


def _require_new_form(page, watch: Watch) -> None:
    """신규 신청서의 제목이 보이고 「해지」가 어디에도 보이지 않을 때만 지나간다. 메뉴·단추의 글자는 제목으로 보지 않는다."""
    title = page.get_by_text(NEW_TITLE).and_(page.locator(":not(a, a *, button, button *, nav *, input)"))
    deadline = time.monotonic() + SCREEN_WAIT
    while True:
        stop_if_unexpected(page, watch)
        if c._visible(page, CANCEL_WORD):
            raise ScreenChanged("신규 신청서여야 할 화면에 「해지」가 보여 입력하지 않고 멈췄습니다. Chrome 화면을 확인하세요.")
        if title.filter(visible=True).count():
            return
        if time.monotonic() >= deadline:
            raise ScreenChanged("신규 신청서의 제목을 찾지 못해 입력하지 않고 멈췄습니다. Chrome 화면의 제목을 확인하세요.")
        page.wait_for_timeout(300)


def _apply(req: Request, history: History, form: str) -> Answer:
    with hometax_page() as page, Watch(page) as watch:
        print("STEP 신청서 화면" + ("(기존 수임 해지 후 등록)" if form == REPLACE else "(신규)"), flush=True)
        page.goto(FORM_URLS[form])
        popups.handle(page)
        try:
            fields = _need(page, watch, (*FORM_FIELDS, "의뢰인 확인 단추"))
            if form == NEW:
                _require_new_form(page, watch)
            _fill_person(fields[:3], req)
            _press(fields[3])
            page.wait_for_timeout(CHECK_WAIT * 1000)
            stop_if_unexpected(page, watch)
            print("STEP 서류 첨부", flush=True)
            _attach(page, watch, req.files)
            stop_if_unexpected(page, watch)
            history.put(APPLYING, existing=form == REPLACE)
            watch.begin_user_turn(APPLY_ACTION)
            print(f"{USER_STEP}: Chrome에서 신청서 이름·고객 정보·서류 3개를 확인하고 「신청하기」를 직접 누르세요.", flush=True)
            return wait_for_user(page, watch, judge_apply, "「신청하기」를 누르기")
        finally:
            _clear_person(page, watch)


def _result(status: str, stage: str, message: str, key: str = "") -> dict:
    return {"status": status, "stage": stage, "message": message, "key": key}


def _unknown(stage: str, detail: str, history: History, key: str) -> dict:
    """「알 수 없음」 결과. 창이 어느 신청을 묻는지 보이도록 기록의 시각과 이번 수임동의서의 것인지를 함께 준다."""
    return {**_result(UNKNOWN, stage, f"{detail} {CHECK_TEXT}".strip(), key),
            "at": history.entries.get(key, {}).get("at", ""), "own": key == history.key}


def engage(req: Request) -> dict:
    with checkpoint.locked():
        history = History(req)
        key = history.unsettled()
        if key:
            stage = "등록 요청" if history.entries[key]["status"] == REGISTERING else "신청서"
            who = "이 수임동의서로 낸" if key == history.key else "같은 성명의"
            return _unknown(stage, f"{who} 앞선 신청의 결과를 모릅니다.", history, key)
        entry = history.entry()
        if entry.get("status") == DONE:
            raise RuntimeError("이 수임동의서로 낸 신청은 이미 접수됐습니다. 홈택스에서 확인하세요. 다시 신청하지 않습니다.")
        registered = entry.get("status") == REGISTERED
        existing = registered and bool(entry.get("existing"))
        if req.replace and not existing:
            raise RuntimeError("기존 수임이 확인된 신청이 아니어서 해지 후 등록 신청서를 열지 않습니다.")
        if existing and not req.replace:
            return _result(CHOICE, "신청서", REPLACE_TEXT)
        print(certificate.confirm_before_submit("홈택스"), flush=True)
        if not (registered or req.registered):
            try:
                answer = c._with_relogin(lambda: _register(req, history))
            except NotPressed:
                history.drop()
                raise
            if answer.outcome == UNKNOWN:
                return _unknown("등록 요청", answer.message, history, history.key)
            if answer.outcome == REJECTED:
                history.drop()
                return _result(REJECTED, "등록 요청", answer.message)
            history.put(REGISTERED, existing=answer.existing)
            print("등록 요청이 접수됐습니다.", flush=True)
            if answer.existing:
                return _result(CHOICE, "등록 요청", REPLACE_TEXT)
        form = REPLACE if req.replace else NEW
        try:
            answer = c._with_relogin(lambda: _apply(req, history, form))
        except NotPressed:
            history.put(REGISTERED, existing=req.replace)
            raise
        if answer.outcome == UNKNOWN:
            return _unknown("신청서", answer.message, history, history.key)
        if answer.outcome == ACCEPTED:
            history.put(DONE)
            return _result(ACCEPTED, "신청서", CONSENT_TEXT)
        history.put(REGISTERED, existing=req.replace or answer.existing)
        if answer.existing and form == NEW:
            return _result(CHOICE, "신청서", REPLACE_TEXT)
        return _result(REJECTED, "신청서", answer.message)


def main(argv: list[str]) -> int:
    """마지막 줄에 `RESULT {json}`, 신청하지 않고 멈췄으면 `ERROR 사유`."""
    sys.stdout.reconfigure(encoding="utf-8")
    if argv != ["run"] and not (len(argv) == 2 and argv[0] in ("release", "accepted")):
        print(__doc__)
        return 2
    with runlog.recording("engagement") as log:
        try:
            if argv[0] == "run":
                result = engage(parse_request(sys.stdin.buffer.read()))
            else:
                result = settle(argv[1], accepted=argv[0] == "accepted")
        except credentials.NeedLoginError as exc:
            print(f"NEED_LOGIN {exc.item_ref}")
            print(f"ERROR {exc}")
            return credentials.EXIT_NEED_LOGIN
        except (credentials.AuthBlockedCredentialError, credentials.AuthRejectedError) as exc:
            print(f"AUTH_BLOCKED {exc.item_ref}")
            print(f"ERROR {credentials.mask_text(str(exc))}")
            return credentials.EXIT_AUTH_BLOCKED
        except Exception as exc:
            runlog.exception()
            if log is not None:
                print(f"실행 기록: {log}")
            # 화면 오류에는 호출 기록이 여러 줄 붙는다. 첫 줄만 보인다(추적은 기록 파일에 가려서 남는다)
            print(f"ERROR {credentials.mask_text((str(exc) or type(exc).__name__).splitlines()[0])}")
            return 1
        print("RESULT " + json.dumps(result, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("hometax.engagement", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
