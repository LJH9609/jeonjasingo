"""지방세 프로그램의 정상 UIA/WM_CHAR 인증 방식을 이용한다.

주의: `OpenProcess(0x1000)`은 보통 권한 `CrossEXService.exe`에서도 자체 DACL 보호로
`ERROR_ACCESS_DENIED(5)`가 나므로(9차 실측) 높은 권한 판정 기준으로 사용하지 않는다.
대신 인증서 창 UIA 자식 요소가 0개일 때 `CrossEX Live Checker` 서비스·UIPI 원인을 안내한다.

확인 단추(10차 실측): 보통 권한 CrossEXService 환경에서 암호 입력 뒤 UIA `invoke()`가
간헐적으로 먹히지 않는 경우가 있어, 짧게 기다려 창이 닫히지 않고 새 오류 창도 없으면
Win32 `BM_CLICK`(확인 단추 ID 1)으로 한 번 폴백하고, 일정 시간 초과 시 취소 단추(ID 2)
또는 `WM_CLOSE`로 창을 닫고 안전 중단한다.
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

WM_NULL = 0x0000
SMTO_ABORTIFHUNG = 0x0002
BM_CLICK = 0x00F5
WM_CLOSE = 0x0010
ID_OK = 1
ID_CANCEL = 2
ID_PASSWORD_EDIT = 4009

DEFAULT_CONFIRM_WAIT = 2.0
DEFAULT_CLOSE_TIMEOUT = 5.0
DEFAULT_POLL_INTERVAL = 0.15
IDLE_PROBE_MS = 300

UIA_EMPTY_MESSAGE = (
    "인증서 창(전자 서명 작성)의 UIA 자식 요소가 0개로 조회되어 자동 입력할 수 없습니다. "
    "CrossEX Live Checker 서비스(LocalSystem) 영향 등으로 CrossEXService가 높은 권한에서 실행 중이면 "
    "Windows UIPI 때문에 보통 권한에서 인증서 창을 읽거나 입력할 수 없습니다. "
    "CrossEX Live Checker 서비스를 중지하고 CrossEXService를 보통 권한으로 실행한 뒤 다시 시도하거나, "
    "인증서 창에 비밀번호를 직접 입력하세요."
)
MISSING_DEPENDENCY_MESSAGE = (
    "인증서 창 제어에 필요한 패키지(pywinauto·pywin32)가 현재 Python에 없습니다. "
    "pywinauto가 설치된 Python(예: py -3.12)으로 실행하거나 "
    "`py -3.12 -m pip install -r requirements-browser.txt` 를 실행하세요."
)
CONFIRM_TIMEOUT_MESSAGE = (
    "인증서 창(전자 서명 작성)의 확인 단추가 응답하지 않아 창을 닫고 자동 로그인을 멈췄습니다. "
    "보안프로그램 상태를 확인한 뒤 다시 시도하거나 인증서 창에서 직접 로그인하세요."
)


class CertDialogError(RuntimeError):
    """인증서 창 제어 중 발생하는 안전한 한국어 안내 오류(비밀 원문 미포함)."""


class CertDialogAccessError(CertDialogError):
    """UIA 자식 요소가 0개여서 인증서 창에 접근할 수 없을 때 발생한다."""


def ensure_available() -> None:
    """Windows에서 인증서 창 제어 패키지(`pywinauto`·`win32gui`) 사용 가능 여부를 확인한다."""
    if os.name != "nt":
        return
    try:
        import win32gui  # noqa: F401
        from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: F401
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: F401
    except ImportError as exc:
        raise CertDialogError(MISSING_DEPENDENCY_MESSAGE) from exc


def find_window() -> int | None:
    if os.name != "nt":
        return None
    try:
        import win32gui
    except ImportError as exc:
        raise CertDialogError(MISSING_DEPENDENCY_MESSAGE) from exc
    found: list[int] = []
    win32gui.EnumWindows(
        lambda h, _: found.append(h)
        if win32gui.IsWindowVisible(h) and "전자 서명 작성" in (win32gui.GetWindowText(h) or "")
        else None,
        None,
    )
    if len(found) > 1:
        raise CertDialogError("인증서 창이 여러 개여서 자동 로그인을 멈춥니다.")
    return found[0] if found else None


def controls(hwnd: int):
    try:
        from pywinauto.controls.uiawrapper import UIAWrapper
        from pywinauto.uia_element_info import UIAElementInfo
    except ImportError as exc:
        raise CertDialogError(MISSING_DEPENDENCY_MESSAGE) from exc

    root = UIAWrapper(UIAElementInfo(hwnd))
    kids = root.children()
    if not kids:
        raise CertDialogAccessError(UIA_EMPTY_MESSAGE)
    lists = [c for c in kids if c.friendly_class_name() == "ListBox"]
    if len(lists) != 1:
        raise CertDialogError("인증서 목록을 식별하지 못했습니다.")
    items = [c for c in lists[0].children() if c.friendly_class_name() == "ListItem"]
    buttons = [c for c in kids if c.friendly_class_name() == "Button" and c.window_text() == "확인"]
    if len(buttons) != 1:
        raise CertDialogError("인증서 확인 버튼을 식별하지 못했습니다.")
    return items, buttons[0]


def select_certificate(items, name: str, cert_index: int | None = None) -> None:
    texts = [" ".join([item.window_text()] + [c.window_text() for c in item.descendants()]) for item in items]
    matching = [item for item, text in zip(items, texts) if name and name in text]
    # CrossEX는 목록 내용의 접근성 텍스트를 비워 둔다.
    # 단일 인증서이거나 사용자가 금고에 cert_index를 지정한 경우에만 순번 선택을 허용한다.
    if not matching and len(items) == 1 and (not texts[0].strip() or not name):
        matching = items
    if not matching and cert_index is not None and 1 <= cert_index <= len(items):
        if not name or all(not text.strip() for text in texts):
            matching = [items[cert_index - 1]]
    if len(matching) != 1:
        raise CertDialogError("설정한 인증서 이름을 한 개로 확인하지 못했습니다.")
    matching[0].select()


def _find_password_edit(win32gui: Any, hwnd: int) -> int:
    edit = win32gui.GetDlgItem(hwnd, ID_PASSWORD_EDIT)
    if edit and win32gui.GetClassName(edit) == "Edit" and win32gui.IsWindowVisible(edit):
        return edit
    enum_children = getattr(win32gui, "EnumChildWindows", None)
    if callable(enum_children):
        edits: list[int] = []
        try:
            enum_children(
                hwnd,
                lambda h, acc: acc.append(h)
                if win32gui.GetClassName(h) == "Edit" and win32gui.IsWindowVisible(h)
                else None,
                edits,
            )
        except Exception:
            edits = []
        if len(edits) == 1:
            return edits[0]
    raise CertDialogError("인증서 암호 입력칸을 확인하지 못했습니다.")


def _find_dialog_button(win32gui: Any, hwnd: int, ctrl_id: int, label: str) -> int | None:
    """대화상자 안의 지정된 ID(또는 텍스트)의 보이는 Win32 Button 핸들을 찾는다."""
    try:
        btn = win32gui.GetDlgItem(hwnd, ctrl_id)
        if btn and win32gui.GetClassName(btn) == "Button" and win32gui.IsWindowVisible(btn):
            return btn
    except Exception:
        pass
    enum_children = getattr(win32gui, "EnumChildWindows", None)
    if callable(enum_children):
        found: list[int] = []
        try:
            enum_children(
                hwnd,
                lambda h, acc: acc.append(h)
                if win32gui.GetClassName(h) == "Button"
                and win32gui.IsWindowVisible(h)
                and (win32gui.GetWindowText(h) or "").strip() == label
                else None,
                found,
            )
        except Exception:
            found = []
        if len(found) == 1:
            return found[0]
    return None


def _post_or_send(win32gui: Any, hwnd: int, message: int, wparam: int = 0, lparam: int = 0) -> None:
    """모달 알림으로 멈추지 않게 가능하면 `PostMessage`를 쓰고, 없으면 `SendMessage`로 보낸다."""
    post = getattr(win32gui, "PostMessage", None)
    if callable(post):
        post(hwnd, message, wparam, lparam)
        return
    win32gui.SendMessage(hwnd, message, wparam, lparam)


def _is_window_open(win32gui: Any, hwnd: int) -> bool:
    try:
        is_window = getattr(win32gui, "IsWindow", None)
        if callable(is_window) and not is_window(hwnd):
            return False
        return bool(win32gui.IsWindowVisible(hwnd))
    except Exception:
        return False


def _is_window_idle(win32gui: Any, win32con: Any, hwnd: int, timeout_ms: int = IDLE_PROBE_MS) -> bool:
    """`SendMessageTimeout(WM_NULL, SMTO_ABORTIFHUNG)`으로 창이 유휴(응답 가능) 상태인지 확인한다.

    첫 클릭의 암호 검증을 처리 중이거나 응답이 없으면 False를 돌려줘 중복 `BM_CLICK` 제출을 막는다.
    """
    probe = getattr(win32gui, "SendMessageTimeout", None)
    if not callable(probe):
        return True
    wm_null = getattr(win32con, "WM_NULL", WM_NULL)
    flags = getattr(win32con, "SMTO_ABORTIFHUNG", SMTO_ABORTIFHUNG)
    try:
        result = probe(hwnd, wm_null, 0, 0, flags, timeout_ms)
    except Exception:
        return False
    if isinstance(result, tuple):
        return bool(result and result[0])
    return bool(result)


def _window_pid(win32gui: Any, hwnd: int) -> int | None:
    getter = getattr(win32gui, "GetWindowThreadProcessId", None)
    if callable(getter):
        try:
            res = getter(hwnd)
            pid = res[1] if isinstance(res, tuple) and len(res) >= 2 else int(res)
            return pid if pid > 0 else None
        except Exception:
            return None
    try:
        import win32process

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return pid if pid > 0 else None
    except Exception:
        return None


def _collect_static_texts(win32gui: Any, hwnd: int) -> list[str]:
    """창 제목과 정적 안내문(Static·RichEdit20W)만 수집한다(Edit 입력칸은 읽지 않음)."""
    texts: list[str] = []
    try:
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if title:
            texts.append(title)
    except Exception:
        pass

    enum_children = getattr(win32gui, "EnumChildWindows", None)
    if callable(enum_children):
        def _enum_child(child_hwnd: int, _: Any) -> None:
            try:
                if win32gui.GetClassName(child_hwnd) in ("Static", "RichEdit20W"):
                    text = (win32gui.GetWindowText(child_hwnd) or "").strip()
                    if text:
                        texts.append(text)
            except Exception:
                pass

        try:
            enum_children(hwnd, _enum_child, None)
        except Exception:
            pass
    return texts


def capture_baseline(win32gui: Any, hwnd: int) -> dict[str, Any]:
    """「확인」 클릭 직전 인증서 창의 PID·기존 창 목록·고정 안내문을 저장한다."""
    pid = _window_pid(win32gui, hwnd)
    pre_texts = set(_collect_static_texts(win32gui, hwnd))
    pre_hwnds: set[int] = {hwnd}
    enum_windows = getattr(win32gui, "EnumWindows", None)
    if pid is not None and callable(enum_windows):
        def _enum_pre(top_hwnd: int, _: Any) -> None:
            try:
                if win32gui.IsWindowVisible(top_hwnd) and _window_pid(win32gui, top_hwnd) == pid:
                    pre_hwnds.add(top_hwnd)
            except Exception:
                pass

        try:
            enum_windows(_enum_pre, None)
        except Exception:
            pass
    return {
        "hwnd": hwnd,
        "pid": pid,
        "pre_hwnds": pre_hwnds,
        "pre_texts": pre_texts,
    }


def _has_new_process_window(win32gui: Any, baseline: dict[str, Any]) -> bool:
    """인증서 창과 같은 프로세스가 「확인」 이후 새 창(오류 알림 등)을 띄웠는지 본다."""
    pid = baseline.get("pid")
    if pid is None:
        return False
    pre_hwnds = baseline.get("pre_hwnds") or set()
    enum_windows = getattr(win32gui, "EnumWindows", None)
    if not callable(enum_windows):
        return False
    detected: list[int] = []

    def _enum_top(top_hwnd: int, _: Any) -> None:
        if detected:
            return
        try:
            if top_hwnd not in pre_hwnds and win32gui.IsWindowVisible(top_hwnd) and _window_pid(win32gui, top_hwnd) == pid:
                detected.append(top_hwnd)
        except Exception:
            pass

    try:
        enum_windows(_enum_top, None)
    except Exception:
        return False
    return bool(detected)


def close_dialog(win32gui: Any, win32con: Any, hwnd: int) -> bool:
    """멈춘 인증서 창을 취소 단추(ID 2) Win32 BM_CLICK 또는 WM_CLOSE로 닫는다."""
    if not _is_window_open(win32gui, hwnd):
        return True
    bm_click = getattr(win32con, "BM_CLICK", BM_CLICK)
    wm_close = getattr(win32con, "WM_CLOSE", WM_CLOSE)
    cancel_btn = _find_dialog_button(win32gui, hwnd, ID_CANCEL, "취소")
    try:
        if cancel_btn:
            _post_or_send(win32gui, cancel_btn, bm_click, 0, 0)
        else:
            _post_or_send(win32gui, hwnd, wm_close, 0, 0)
        return True
    except Exception:
        return False


def _wait_dialog_response(
    win32gui: Any,
    hwnd: int,
    baseline: dict[str, Any],
    timeout: float,
    poll_interval: float,
) -> str:
    """창이 닫히거나('closed') 같은 프로세스의 새 알림 창이 뜰 때까지('popup') 기다린다."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if not _is_window_open(win32gui, hwnd):
            return "closed"
        if _has_new_process_window(win32gui, baseline):
            return "popup"
        if time.monotonic() >= deadline:
            return "stuck"
        time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))


def find_rejection_window(
    baseline: dict[str, Any] | None,
    is_rejection: Callable[[str], bool],
) -> str | None:
    """인증서 창과 같은 프로세스가 「확인」 이후 새로 띄운 알림창·추가 문구에서만 거절을 탐지한다."""
    if not baseline or baseline.get("pid") is None:
        return None
    try:
        import win32gui
    except ImportError:
        return None

    target_pid = baseline["pid"]
    cert_hwnd = baseline.get("hwnd")
    pre_hwnds = baseline.get("pre_hwnds") or set()
    pre_texts = baseline.get("pre_texts") or set()
    found: list[str] = []

    def _enum_top(hwnd: int, _: Any) -> None:
        if found:
            return
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return
            if _window_pid(win32gui, hwnd) != target_pid:
                return
            if hwnd == cert_hwnd:
                added = [t for t in _collect_static_texts(win32gui, hwnd) if t not in pre_texts]
                if not added:
                    return
                candidate = " ".join(added)
            elif hwnd not in pre_hwnds:
                texts = _collect_static_texts(win32gui, hwnd)
                if not texts:
                    return
                candidate = " ".join(texts)
            else:
                return
            if is_rejection(candidate):
                found.append(candidate[:160])
        except Exception:
            pass

    try:
        win32gui.EnumWindows(_enum_top, None)
    except Exception:
        return None
    return found[0] if found else None


def enter(
    hwnd: int,
    secret: Any,
    *,
    confirm_wait: float = DEFAULT_CONFIRM_WAIT,
    close_timeout: float = DEFAULT_CLOSE_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
) -> dict[str, Any]:
    import win32con
    import win32gui

    items, confirm = controls(hwnd)
    select_certificate(items, secret.certificate_name, cert_index=getattr(secret, "cert_index", None))
    edit = _find_password_edit(win32gui, hwnd)
    if win32gui.SendMessage(edit, win32con.WM_GETTEXTLENGTH, 0, 0):
        raise CertDialogError("인증서 암호가 이미 입력되어 있어 덮어쓰지 않습니다.")

    typed_len = 0

    def _type_password(password: str) -> None:
        nonlocal typed_len
        for char in password:
            win32gui.SendMessage(edit, win32con.WM_CHAR, ord(char), 0)
        if win32gui.SendMessage(edit, win32con.WM_GETTEXTLENGTH, 0, 0) != len(password):
            raise CertDialogError("인증서 암호 입력을 확인하지 못했습니다. 재입력하지 않습니다.")
        typed_len = len(password)

    if hasattr(secret, "use_password") and callable(secret.use_password):
        secret.use_password(_type_password)
    else:
        _type_password(secret.password)
    baseline = capture_baseline(win32gui, hwnd)
    confirm.invoke()

    # 최소 목(win32gui.IsWindow 없음)이 아닌 실제 Win32 환경에서는 확인 단추 반응을 확인한다.
    if not callable(getattr(win32gui, "IsWindow", None)):
        return baseline

    state = _wait_dialog_response(win32gui, hwnd, baseline, confirm_wait, poll_interval)
    if state in ("closed", "popup"):
        return baseline

    # 10차 실측: UIA invoke()가 간헐적으로 먹히지 않고 창이 그대로 멈출 때만
    # (새 알림 창이 없고, 창이 유휴 상태이며, 입력칸 길이도 그대로일 때)
    # Win32 BM_CLICK(ID 1 확인 단추)으로 1회 폴백한다.
    if not _is_window_idle(win32gui, win32con, hwnd):
        # 첫 클릭의 암호 검증을 처리 중이면 중복 제출(오류 횟수 증가)을 막기 위해 폴백하지 않는다.
        return baseline

    try:
        current_len = win32gui.SendMessage(edit, win32con.WM_GETTEXTLENGTH, 0, 0)
    except Exception:
        current_len = typed_len
    if current_len != typed_len:
        # 이미 제출이 처리되어 암호칸이 변했다면 중복 제출하지 않는다.
        return baseline

    ok_btn = _find_dialog_button(win32gui, hwnd, ID_OK, "확인")
    if ok_btn:
        bm_click = getattr(win32con, "BM_CLICK", BM_CLICK)
        _post_or_send(win32gui, ok_btn, bm_click, 0, 0)

    state = _wait_dialog_response(win32gui, hwnd, baseline, close_timeout, poll_interval)
    if state in ("closed", "popup"):
        return baseline

    # 확인 단추가 끝내 응답하지 않으면 취소(ID 2) 또는 WM_CLOSE로 창을 닫고 안전 중단한다.
    close_dialog(win32gui, win32con, hwnd)
    raise CertDialogError(CONFIRM_TIMEOUT_MESSAGE)
