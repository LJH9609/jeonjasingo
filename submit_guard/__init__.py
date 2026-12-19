"""제출 계열 단추 잠금(안전장치 1, 2026-12-18 사용자 규칙 「신고 제출은 사용자만 한다」).

프로그램(AI 작업자·명령줄·자동 실행 포함)은 「제출」·「신고서 제출하기」·「전자파일 제출하기」 같은 제출 계열 단추와
「제출하시겠습니까」 같은 제출 확인 창, 로그인 뒤의 제출 전자서명을 누르지 않는다. 누르려 하면 `SubmitBlocked`로 멈춘다.

푸는 길은 하나뿐이다: 누르기 직전 Windows 확인 창(제목에 「사용자 전용」, 기본 단추 「아니요」, 60초 지나면 아니요)에서
사용자가 「예」를 누르면 그 `user_approved` 블록 안에서만 허용한다. 명령줄 플래그·환경변수로는 풀리지 않는다.
AI는 이 창의 「예」를 누르지 않는다(AGENTS.md).

판정 규칙은 `rules.json` 하나에 두고 위택스 Node 쪽(`wetax/submit_guard.mjs`)도 같은 파일을 읽는다.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from pathlib import Path

RULES = json.loads((Path(__file__).with_name("rules.json")).read_text(encoding="utf-8"))
_SUBMIT_WORDS = tuple(RULES["submit_words"])
_ALLOWED_LABELS = frozenset(RULES["allowed_labels"])
_SUBMIT_DIALOG = re.compile(RULES["submit_dialog_pattern"])
_ALLOWED_DIALOG = re.compile(RULES["allowed_dialog_pattern"])
_DIALOG_BUTTONS = frozenset(RULES["dialog_buttons"])
_WARNING_TEXT = RULES["warning_dialog_text"]
_WARNING_SAFE = RULES["warning_dialog_safe_button"]

TITLE = "사용자 전용 확인 - 전자신고 제출 (AI·자동 작업은 누르지 않음)"
CERT_TITLE = "사용자 전용 확인 - 제출에 쓸 공동인증서 (AI·자동 작업은 누르지 않음)"
ASK_TIMEOUT_MS = 60_000
AI_NOTE = "이 창은 사용자 전용입니다. AI·자동 작업은 「예」를 누르지 않고 멈춰서 보고합니다."


class SubmitBlocked(RuntimeError):
    """프로그램이 제출 계열 단추·확인 창·서명을 누르려 했는데 사용자 확인이 없어 멈췄다."""


def _compact(text: str | None) -> str:
    return "".join(str(text or "").split())


def is_submit_label(label: str | None) -> bool:
    """단추 글자가 제출 계열인가. 검증에 꼭 필요한 이동 단추(「제출하러 가기」 등)만 예외로 둔다."""
    text = _compact(label)
    if not text or text in _ALLOWED_LABELS:
        return False
    return any(word in text for word in _SUBMIT_WORDS)


def is_submit_dialog(message: str | None) -> bool:
    """확인 창 문구가 제출·접수·서명을 묻는가(「제출이 완료되었습니다」 같은 결과 알림은 아니다)."""
    text = _compact(message)
    if not text or _ALLOWED_DIALOG.search(text):
        return False
    return bool(_SUBMIT_DIALOG.search(text))


def is_submit_click(label: str | None, box: str | None = "") -> bool:
    """누를 요소의 글자(label)와 그 요소가 든 창의 글자(box)로 제출 계열인지 본다.

    제출을 묻는 창 안의 확인·예·취소 단추는 모두 막는다(홈택스 경고 창은 [취소]가 「그대로 제출」이다).
    예외는 그 경고 창의 [확인](경고 목록 보기, 2026-10-27 실측) 하나다."""
    if is_submit_label(label):
        return True
    button = _compact(label).lower()
    if box and button in _DIALOG_BUTTONS and is_submit_dialog(box):
        return not (_WARNING_TEXT in _compact(box) and button == _WARNING_SAFE)
    return False


_lock = threading.Lock()
_approved = 0


def approved() -> bool:
    return _approved > 0


def _blocked_message(what: str) -> str:
    return (f"「{what}」는 제출 계열이라 프로그램이 누르지 않습니다. 제출은 사용자가 Chrome 화면에서 직접 합니다. "
            "(AI·자동 작업은 여기서 멈추고 보고합니다.)")


def check(label: str | None, box: str | None = "") -> None:
    """제출 계열 클릭이면 사용자 확인 블록 안에서만 통과시킨다."""
    if is_submit_click(label, box) and not approved():
        raise SubmitBlocked(_blocked_message(_compact(label)[:40] or "제출"))


def check_dialog(message: str | None) -> None:
    """브라우저 확인 창(confirm)을 「확인」으로 받기 전에 부른다."""
    if is_submit_dialog(message) and not approved():
        raise SubmitBlocked(_blocked_message(" ".join(str(message or "").split())[:40]))


def check_signature() -> None:
    """로그인 뒤 뜬 인증서 창(제출 전자서명)에 서명하기 전에 부른다. 로그인 서명은 부르지 않는다."""
    if not approved():
        raise SubmitBlocked(_blocked_message("제출 전자서명"))


def _message_box(title: str, text: str, timeout_ms: int = ASK_TIMEOUT_MS) -> bool:
    """Windows 확인 창. 「예」만 참이다. 창을 띄우지 못하거나 시간이 지나면 거짓(막는 쪽)."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        flags = 0x4 | 0x30 | 0x100 | 0x1000 | 0x10000 | 0x40000  # 예/아니요·경고·기본 아니요·시스템 모달·앞으로·맨 위
        box = ctypes.windll.user32.MessageBoxTimeoutW  # 시간이 지나면 32000을 돌려준다
        box.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_ushort,
                        ctypes.c_uint]
        return box(None, text, title, flags, 0, timeout_ms) == 6  # IDYES
    except Exception:
        return False


ask_user = _message_box  # 시험은 이것을 바꿔 끼운다(실제 창을 띄우지 않는다)


def ask(title: str, lines: list[str] | tuple[str, ...]) -> bool:
    text = "\n".join([*lines, "", f"{ASK_TIMEOUT_MS // 1000}초 안에 「예」를 누르지 않으면 멈춥니다.", AI_NOTE])
    return bool(ask_user(title, text))


@contextlib.contextmanager
def user_approved(what: str, details: list[str] | tuple[str, ...] = ()):
    """사용자가 Windows 확인 창에서 「예」를 누른 경우에만 이 블록 안의 제출 계열 클릭을 허용한다."""
    global _approved
    print(f"STEP 사용자 확인 대기: {what}", flush=True)
    if not ask(TITLE, [f"프로그램이 다음을 누르려 합니다: {what}", *details, "",
                       "화면을 보고 직접 확인했으면 「예」, 아니면 「아니요」를 누르세요."]):
        raise SubmitBlocked(f"사용자 확인 창에서 「예」를 받지 못해 누르지 않았습니다: {what}. "
                            "제출은 사용자가 Chrome 화면에서 직접 하세요.")
    with _lock:
        _approved += 1
    try:
        yield
    finally:
        with _lock:
            _approved -= 1
