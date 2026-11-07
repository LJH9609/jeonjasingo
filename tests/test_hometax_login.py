import pytest

from hometax import login


class Control:
    def __init__(self, events, name, count=1, visible=True):
        self.events, self.name, self.n, self.visible = events, name, count, visible

    def is_visible(self):
        return self.visible

    def count(self):
        return self.n() if callable(self.n) else self.n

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
    def __init__(self, *, button_count=1, ignored_tab_clicks=0):
        self.events = []
        self.button_count = button_count
        self.ignored_tab_clicks = ignored_tab_clicks  # 막 뜬 화면은 스크립트가 붙기 전 클릭을 무시한다

    def wait_for_timeout(self, ms):
        self.events.append(('wait', ms))

    def get_by_role(self, role, *, name, exact):
        assert role == 'button' and exact
        return Control(self.events, name, self.button_count if name == '로그인' else 1)

    def locator(self, selector):
        assert selector in ("input[id$='_iptUserId']:visible", "input[id$='_iptUserPw']:visible")
        def shown():  # Playwright locator처럼 부를 때마다 화면을 다시 센다
            return int(sum(1 for name, _ in self.events if name == '아이디 로그인') > self.ignored_tab_clicks)
        return Control(self.events, selector, count=shown)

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


def test_tab_is_clicked_again_when_the_fresh_page_ignored_the_first_click(monkeypatch):
    # 2026-10-30 실측: Chrome을 새로 띄운 직후 「아이디 로그인」 클릭이 무시돼 아이디 칸을 30초 기다리다 멈췄다.
    clock = iter(range(0, 1000))
    monkeypatch.setattr(login.time, "monotonic", lambda: next(clock) * 0.5)
    page = Screen(ignored_tab_clicks=1)
    login._open_id_login(page, 'synthetic-user', 'synthetic-password')
    assert [name for name, _ in page.events].count('아이디 로그인') == 2
    assert page.events[-1] == ('로그인', {'no_wait_after': True})


def test_tab_that_never_opens_stops_with_a_clear_message(monkeypatch):
    clock = iter(range(0, 10000))
    monkeypatch.setattr(login.time, "monotonic", lambda: next(clock) * 0.5)
    page = Screen(ignored_tab_clicks=99)
    with pytest.raises(RuntimeError, match='아이디 로그인 칸'):
        login._open_id_login(page, 'synthetic-user', 'synthetic-password')
    assert not any(name == '로그인' for name, _ in page.events)


def test_password_is_not_typed_again_when_the_certificate_window_shows_a_failure():
    # 2026-11-07 실측: 창 안의 「인증서 로그인에 실패하였습니다」를 보지 못하고 비밀번호를 세 번 넣었다.
    typed = []

    class Field:
        def __init__(self, text=""):
            self.text = text

        def count(self):
            return 1

        def is_visible(self):
            return True

        def filter(self, **kwargs):
            return self

        @property
        def first(self):
            return self

        def inner_text(self):
            return self.text

        def click(self):
            typed.append('click')

        def press_sequentially(self, value, delay=0):
            typed.append('typed')

    class Frame:
        def locator(self, selector):
            return Field("인증서 로그인에 실패하였습니다.\n다시 시도해 주세요.") if selector == "#alert_msg" else Field()

    class Page:
        def frame(self, name):
            return Frame()

    with pytest.raises(RuntimeError, match='더 넣지 않습니다'):
        login._sign(Page(), 'synthetic-password')
    assert typed == []
