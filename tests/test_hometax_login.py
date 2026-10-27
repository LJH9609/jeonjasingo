import pytest

from hometax import login


class Control:
    def __init__(self, events, name, count=1, visible=True):
        self.events, self.name, self.n, self.visible = events, name, count, visible

    def is_visible(self):
        return self.visible

    def count(self):
        return self.n

    def filter(self, **kwargs):
        return self

    @property
    def first(self):
        return self

    def click(self, **kwargs):
        self.events.append((self.name, kwargs))

    def fill(self, value):
        self.events.append((self.name, 'filled'))


class Screen:
    def __init__(self, *, button_count=1):
        self.events = []
        self.button_count = button_count

    def get_by_role(self, role, *, name, exact):
        assert role == 'button' and exact
        return Control(self.events, name, self.button_count if name == '로그인' else 1)

    def locator(self, selector):
        assert selector in ("input[id$='_iptUserId']:visible", "input[id$='_iptUserPw']:visible")
        return Control(self.events, selector)

    def get_by_text(self, *args, **kwargs):
        raise AssertionError('이미 열린 로그인 화면의 머리글을 다시 누르면 안 됨')


def test_full_login_page_uses_actual_tab_and_does_not_wait_for_main_navigation():
    page = Screen()
    login._open_id_login(page, 'synthetic-user', 'synthetic-password')
    assert page.events[0] == ('아이디 로그인', {})
    assert page.events[-1] == ('로그인', {'no_wait_after': True})
    assert 'synthetic-password' not in repr(page.events)


def test_multiple_login_buttons_stop_before_authentication():
    page = Screen(button_count=2)
    with pytest.raises(RuntimeError, match='한 개로'):
        login._open_id_login(page, 'synthetic-user', 'synthetic-password')
    assert not any(name == '로그인' for name, _ in page.events)
