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
