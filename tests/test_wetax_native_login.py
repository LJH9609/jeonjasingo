import pytest

from wetax import native_login
from wetax.login import LoginSecret
from wetax.native_login import select_certificate


class Item:
    def __init__(self, text=""):
        self.text = text
        self.selected = False

    def window_text(self):
        return self.text

    def descendants(self):
        return []

    def select(self):
        self.selected = True


def test_single_protected_certificate_is_selected():
    item = Item()
    select_certificate([item], "synthetic certificate")
    assert item.selected


@pytest.mark.parametrize("items", [[], [Item(), Item()], [Item("other certificate")]])
def test_unknown_or_multiple_certificates_are_not_selected(items):
    with pytest.raises(RuntimeError):
        select_certificate(items, "synthetic certificate")
    assert not any(item.selected for item in items)


def test_named_certificate_is_selected_among_multiple():
    items = [Item("other certificate"), Item("synthetic certificate")]
    select_certificate(items, "synthetic certificate")
    assert not items[0].selected and items[1].selected


@pytest.mark.parametrize('existing,mismatch', [(True, False), (False, True), (False, False)])
def test_native_password_is_entered_once_and_confirm_requires_verified_length(monkeypatch, existing, mismatch):
    import sys
    from types import SimpleNamespace
    chars = []
    confirmed = []
    secret = LoginSecret('synthetic certificate', 'synthetic-password')
    def send(hwnd, message, char, extra):
        if message == 1:
            chars.append(char)
            return 0
        return 1 if existing else max(0, len(chars) - int(mismatch))
    monkeypatch.setitem(sys.modules, 'win32con', SimpleNamespace(WM_CHAR=1, WM_GETTEXTLENGTH=2))
    monkeypatch.setitem(sys.modules, 'win32gui', SimpleNamespace(
        GetDlgItem=lambda *args: 1, GetClassName=lambda h: 'Edit', IsWindowVisible=lambda h: True,
        SendMessage=send))
    monkeypatch.setattr(native_login, 'controls', lambda hwnd: ([Item()], SimpleNamespace(invoke=lambda: confirmed.append(True))))
    if existing or mismatch:
        with pytest.raises(RuntimeError):
            native_login.enter(1, secret)
        assert not confirmed
    else:
        native_login.enter(1, secret)
        assert confirmed == [True]
    assert len(chars) == (0 if existing else len(secret.password))


def test_uia_zero_children_raises_crossex_live_checker_guidance(monkeypatch):
    import sys
    from types import SimpleNamespace

    class EmptyRoot:
        def __init__(self, info):
            self.info = info

        def children(self):
            return []

    monkeypatch.setitem(sys.modules, "pywinauto", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "pywinauto.controls", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "pywinauto.controls.uiawrapper", SimpleNamespace(UIAWrapper=EmptyRoot))
    monkeypatch.setitem(sys.modules, "pywinauto.uia_element_info", SimpleNamespace(UIAElementInfo=lambda h: h))

    with pytest.raises(native_login.CertDialogAccessError) as exc_info:
        native_login.controls(1234)
    msg = str(exc_info.value)
    assert "0개" in msg
    assert "CrossEX Live Checker" in msg
    assert "UIPI" in msg


def test_multiple_blank_crossex_items_allow_explicit_cert_index():
    items = [Item(""), Item("")]
    select_certificate(items, "세무사인증서", cert_index=2)
    assert not items[0].selected and items[1].selected


def _setup_win32_dialog(
    monkeypatch,
    *,
    invoke_closes=False,
    bm_click_closes=False,
    invoke_spawns_popup=False,
    window_busy=False,
    busy_raises=False,
):
    import sys
    from types import SimpleNamespace

    state = {
        "open": True,
        "popup_open": False,
        "chars": [],
        "posted": [],
        "invoked": 0,
        "idle_probes": [],
    }
    CERT_HWND = 100
    EDIT_HWND = 200
    OK_HWND = 201
    CANCEL_HWND = 202
    POPUP_HWND = 300
    PID = 4242

    def get_dlg_item(hwnd, ctrl_id):
        return {4009: EDIT_HWND, 1: OK_HWND, 2: CANCEL_HWND}.get(ctrl_id, 0)

    def get_class_name(hwnd):
        return {EDIT_HWND: "Edit", OK_HWND: "Button", CANCEL_HWND: "Button"}.get(hwnd, "#32770")

    def get_window_text(hwnd):
        return {
            CERT_HWND: "전자 서명 작성",
            OK_HWND: "확인",
            CANCEL_HWND: "취소",
            POPUP_HWND: "인증서 비밀번호가 틀렸습니다.",
        }.get(hwnd, "")

    def is_window(hwnd):
        if hwnd == CERT_HWND:
            return state["open"]
        if hwnd == POPUP_HWND:
            return state["popup_open"]
        return hwnd in (EDIT_HWND, OK_HWND, CANCEL_HWND)

    def send_message(hwnd, msg, wparam, lparam):
        if msg == 1:
            state["chars"].append(wparam)
            return 0
        if msg == 2:
            return len(state["chars"])
        return 0

    def post_message(hwnd, msg, wparam, lparam):
        state["posted"].append((hwnd, msg))
        if hwnd == OK_HWND and msg == native_login.BM_CLICK and bm_click_closes:
            state["open"] = False
        if hwnd == CANCEL_HWND and msg == native_login.BM_CLICK:
            state["open"] = False
        return 1

    def enum_windows(cb, param):
        for h in (CERT_HWND, POPUP_HWND):
            if is_window(h):
                cb(h, param)

    def invoke():
        state["invoked"] += 1
        if invoke_closes:
            state["open"] = False
        if invoke_spawns_popup:
            state["popup_open"] = True

    def send_message_timeout(hwnd, msg, wparam, lparam, flags, timeout_ms):
        state["idle_probes"].append((hwnd, msg, flags, timeout_ms))
        if busy_raises:
            raise OSError("ERROR_TIMEOUT")
        return (0, 0) if window_busy else (1, 0)

    monkeypatch.setitem(
        sys.modules,
        "win32con",
        SimpleNamespace(
            WM_NULL=native_login.WM_NULL,
            SMTO_ABORTIFHUNG=native_login.SMTO_ABORTIFHUNG,
            WM_CHAR=1,
            WM_GETTEXTLENGTH=2,
            BM_CLICK=native_login.BM_CLICK,
            WM_CLOSE=native_login.WM_CLOSE,
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "win32gui",
        SimpleNamespace(
            GetDlgItem=get_dlg_item,
            GetClassName=get_class_name,
            GetWindowText=get_window_text,
            IsWindow=is_window,
            IsWindowVisible=is_window,
            SendMessage=send_message,
            SendMessageTimeout=send_message_timeout,
            PostMessage=post_message,
            EnumWindows=enum_windows,
            GetWindowThreadProcessId=lambda h: (1, PID),
        ),
    )
    monkeypatch.setattr(native_login, "controls", lambda hwnd: ([Item()], SimpleNamespace(invoke=invoke)))
    return state, CERT_HWND, OK_HWND, CANCEL_HWND


def test_enter_skips_bm_click_when_uia_invoke_closes_dialog(monkeypatch):
    state, cert_hwnd, _, _ = _setup_win32_dialog(monkeypatch, invoke_closes=True)
    secret = LoginSecret("synthetic", "pw1234")
    native_login.enter(cert_hwnd, secret, confirm_wait=0.05, close_timeout=0.05, poll_interval=0.01)
    assert state["invoked"] == 1
    assert state["posted"] == []


def test_enter_falls_back_to_win32_bm_click_when_uia_invoke_is_ignored(monkeypatch):
    state, cert_hwnd, ok_hwnd, _ = _setup_win32_dialog(monkeypatch, invoke_closes=False, bm_click_closes=True)
    secret = LoginSecret("synthetic", "pw1234")
    native_login.enter(cert_hwnd, secret, confirm_wait=0.03, close_timeout=0.05, poll_interval=0.01)
    assert state["invoked"] == 1
    assert state["posted"] == [(ok_hwnd, native_login.BM_CLICK)]
    assert state["open"] is False


def test_enter_never_clicks_ok_twice_when_rejection_popup_appears(monkeypatch):
    state, cert_hwnd, _, _ = _setup_win32_dialog(monkeypatch, invoke_closes=False, invoke_spawns_popup=True)
    secret = LoginSecret("synthetic", "pw1234")
    baseline = native_login.enter(cert_hwnd, secret, confirm_wait=0.03, close_timeout=0.05, poll_interval=0.01)
    assert state["invoked"] == 1
    assert state["posted"] == []
    found = native_login.find_rejection_window(baseline, lambda text: "비밀번호가 틀" in text)
    assert found is not None and "비밀번호가 틀" in found


def test_enter_closes_dialog_and_aborts_safely_when_confirm_times_out(monkeypatch):
    state, cert_hwnd, ok_hwnd, cancel_hwnd = _setup_win32_dialog(
        monkeypatch, invoke_closes=False, bm_click_closes=False
    )
    secret = LoginSecret("synthetic", "pw1234")
    with pytest.raises(native_login.CertDialogError, match="창을 닫고 자동 로그인을 멈췄습니다"):
        native_login.enter(cert_hwnd, secret, confirm_wait=0.02, close_timeout=0.04, poll_interval=0.01)
    assert state["posted"] == [(ok_hwnd, native_login.BM_CLICK), (cancel_hwnd, native_login.BM_CLICK)]
    assert state["open"] is False


@pytest.mark.parametrize("busy_raises", [False, True])
def test_enter_skips_bm_click_fallback_when_dialog_is_busy(monkeypatch, busy_raises):
    state, cert_hwnd, _, _ = _setup_win32_dialog(
        monkeypatch,
        invoke_closes=False,
        bm_click_closes=True,
        window_busy=True,
        busy_raises=busy_raises,
    )
    secret = LoginSecret("synthetic", "pw1234")
    baseline = native_login.enter(cert_hwnd, secret, confirm_wait=0.02, close_timeout=0.04, poll_interval=0.01)
    assert native_login.DEFAULT_CONFIRM_WAIT == 2.0
    assert state["invoked"] == 1
    assert state["idle_probes"] == [
        (cert_hwnd, native_login.WM_NULL, native_login.SMTO_ABORTIFHUNG, native_login.IDLE_PROBE_MS)
    ]
    assert state["posted"] == []
    assert state["open"] is True
    assert baseline["hwnd"] == cert_hwnd
