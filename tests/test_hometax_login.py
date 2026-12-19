from pathlib import Path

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


# --- 아이디 칸이 안 열릴 때 화면을 새로 열어 한 번 더 하기 (2026-12-17 새 PC 첫 실행) ---

class Request:
    def __init__(self, url, resource_type='script'):
        self.url, self.resource_type = url, resource_type


class Window:
    def __init__(self, closed=False):
        self.closed = closed

    def is_closed(self):
        return self.closed


class ReopenScreen(Screen):
    """보안 스크립트 응답이 오지 않아 탭에 동작이 붙지 않는 화면. good_after번째로 새로 열면 정상이 된다."""

    VERA = 'https://sesw.example.test/secs/veraportNX/veraport20.js?key=HIDDEN'

    def __init__(self, good_after=None, **kwargs):
        super().__init__(**kwargs)
        self.handlers, self.opened, self.good_after = {}, 0, good_after
        self.pending = Request(self.VERA)
        self.ignored_tab_clicks = 10**6

    def on(self, event, handler):
        self.handlers[event] = handler

    def get_by_role(self, role, *, name, exact):
        if name == '아이디 로그인' and not any(kind == 'request' for kind, _ in self.events):
            self.events.append(('request', None))
            self.handlers['request'](Request('https://example.test/logo.png', 'image'))
            self.handlers['request'](self.pending)
        return super().get_by_role(role, name=name, exact=exact)

    def goto(self, url, **kwargs):
        self.events.append(('goto', url))
        self.opened += 1
        if self.good_after is not None and self.opened >= self.good_after:
            self.ignored_tab_clicks = 0
            self.handlers['requestfailed'](self.pending)  # 새로 열면 앞 화면의 요청은 끊긴다


def reopen(page, monkeypatch, messages=()):
    clock = iter(range(0, 10**6))
    monkeypatch.setattr(login.time, 'monotonic', lambda: next(clock) * 0.5)
    monkeypatch.setattr(login.popups, 'visible_messages', lambda page: list(messages))
    login._enter_id_login(page, 'synthetic-user', 'synthetic-password')


def names(page):
    return [name for name, _ in page.events]


def test_login_screen_is_reopened_once_when_the_tab_never_became_ready(monkeypatch, capsys):
    page = ReopenScreen(good_after=1)
    reopen(page, monkeypatch)
    assert [e for e in page.events if e[0] == 'goto'] == [('goto', login.MAIN_URL)]
    before = names(page)[:names(page).index('goto')]
    assert before.count('아이디 로그인') == login.TAB_TRIES
    assert not any('ipt' in name for name in before)  # 새로 열기 전에는 아이디·비밀번호를 넣지 않는다
    assert names(page).count('로그인') == 1
    out = capsys.readouterr().out
    assert 'sesw.example.test/secs/veraportNX/veraport20.js' in out
    assert 'HIDDEN' not in out and 'logo.png' not in out and 'synthetic' not in out


def test_reopened_screen_that_still_fails_stops_without_typing(monkeypatch):
    page = ReopenScreen()
    with pytest.raises(login.IdFormNotOpened, match='veraport20.js') as stopped:
        reopen(page, monkeypatch)
    assert '아이디 로그인 칸' in str(stopped.value)
    assert names(page).count('goto') == 1
    assert '로그인' not in names(page) and not any('ipt' in name for name in names(page))


def test_unknown_notice_stops_instead_of_reopening(monkeypatch):
    page = ReopenScreen(good_after=1)
    with pytest.raises(RuntimeError, match='보안프로그램 설치'):
        reopen(page, monkeypatch, messages=['보안프로그램 설치가 필요합니다'])
    assert 'goto' not in names(page) and '로그인' not in names(page)


@pytest.mark.parametrize('closed', [False, True])
def test_new_window_stops_instead_of_reopening(monkeypatch, closed):
    page = ReopenScreen(good_after=1)
    shown = page.get_by_role

    def popup_then(*args, **kwargs):
        if page.handlers.get('popup') and 'popup' not in names(page):
            page.events.append(('popup', None))
            page.handlers['popup'](Window(closed))
        return shown(*args, **kwargs)

    page.get_by_role = popup_then
    if closed:  # 스스로 닫힌 창은 남은 안내가 없으므로 이어 간다
        reopen(page, monkeypatch)
        assert names(page).count('goto') == 1
    else:
        with pytest.raises(RuntimeError, match='새 창'):
            reopen(page, monkeypatch)
        assert 'goto' not in names(page)


def test_failure_after_the_form_opened_is_never_retried(monkeypatch):
    page = ReopenScreen(button_count=2)
    page.ignored_tab_clicks = 0
    with pytest.raises(RuntimeError, match='한 개로'):
        reopen(page, monkeypatch)
    assert 'goto' not in names(page)


def test_settling_waits_for_the_files_of_the_first_screen(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(login.time, 'monotonic', lambda: clock[0])
    waiting = {'파일'}

    class Page:
        def wait_for_timeout(self, ms):
            clock[0] += ms / 1000
            if clock[0] >= 3:
                waiting.clear()

    login._wait_settled(Page(), waiting)
    # 마지막으로 받는 중이던 확인(0.25초 간격)부터 센다
    assert 3 + login.SETTLE_QUIET - 0.25 <= clock[0] < 3 + login.SETTLE_QUIET + 0.5
    clock[0], waiting = 0.0, {'끝나지 않는 파일'}
    monkeypatch.setattr(Page, 'wait_for_timeout', lambda self, ms: clock.__setitem__(0, clock[0] + ms / 1000))
    login._wait_settled(Page(), waiting)
    assert clock[0] == pytest.approx(login.SETTLE_MAX)


# --- 머리글 「로그인」이 안 보이면 로그인 화면 주소로 바로 가기 (2026-12-19 Chrome 재시작 직후 두 번 멈춤) ---

from submit_guard import playwright_lock  # noqa: E402


class NoHeaderScreen(Screen):
    """첫 화면에 머리글 「로그인」이 보이지 않는다. header_after_reload이면 새로 연 뒤에는 보인다."""

    def __init__(self, header_after_reload=True):
        super().__init__()
        self.header_after_reload, self.went = header_after_reload, False

    def get_by_role(self, role, *, name, exact):
        control = super().get_by_role(role, name=name, exact=exact)
        if name == '아이디 로그인':
            control.visible = any(n == '머리글 눌림' for n, _ in self.events)
        return control

    def get_by_text(self, text, *, exact):
        assert text == '로그인' and exact
        screen = self

        class Header(Control):
            def click(self, **kwargs):
                screen.events.append(('머리글', kwargs))
                if not (screen.went and screen.header_after_reload):
                    raise playwright_lock.TargetNotFound('누를 요소를 찾지 못했습니다(화면에 없음, 제출 잠금 아님)')
                screen.events.append(('머리글 눌림', None))
        return Header(screen.events, '머리글')

    def goto(self, url, **kwargs):
        self.events.append(('goto', url))
        self.went = True


def test_missing_header_reopens_the_first_screen_once(capsys):
    page = NoHeaderScreen()
    login._open_id_login(page, 'synthetic-user', 'synthetic-password')
    header = [kw for name, kw in page.events if name == '머리글']
    assert header == [{'no_wait_after': True, 'timeout': login.HEADER_WAIT * 1000}] * 2
    assert [e for e in page.events if e[0] == 'goto'] == [('goto', login.MAIN_URL)]
    assert names(page).index('goto') < names(page).index('머리글 눌림') < names(page).index('아이디 로그인')
    assert page.events[-1] == ('로그인', {'no_wait_after': True})
    assert '첫 화면을 새로 엽니다' in capsys.readouterr().out


def test_header_missing_after_reopening_stops_before_typing():
    page = NoHeaderScreen(header_after_reload=False)
    with pytest.raises(login.LoginScreenNotFound, match='아이디·비밀번호는 넣지 않았습니다'):
        login._open_id_login(page, 'synthetic-user', 'synthetic-password')
    assert names(page).count('goto') == 1 and names(page).count('머리글') == 2
    assert '아이디 로그인' not in names(page) and not any('ipt' in name for name in names(page))


def test_submit_lock_is_not_swallowed_by_the_header_fallback():
    page = NoHeaderScreen()

    class Blocked(Control):
        def click(self, **kwargs):
            raise login.submit_guard.SubmitBlocked('제출 계열')
    page.get_by_text = lambda *a, **k: Blocked(page.events, '머리글')
    with pytest.raises(login.submit_guard.SubmitBlocked):
        login._open_id_login(page, 'synthetic-user', 'synthetic-password')
    assert 'goto' not in names(page)


def test_failed_login_leaves_a_masked_screen_record(tmp_path, monkeypatch):
    monkeypatch.setattr(login.runlog, 'folder', lambda: tmp_path)

    class Body:
        def inner_text(self, timeout=None):
            return ('홍길동 회원정보조회 로그아웃 홍길동 님 홍길동님께 추천 홈택스 로그인 900101-1234567 사업자 123-45-67890 전화 010-1234-5678 '
                    'someone@example.test 납부세액 1,234,000원')

    class Shot:
        url = 'https://hometax.go.kr/websquare/websquare.html?w2xPath=/ui/pp/index_pp.xml&secret=1'

        def screenshot(self, path, timeout=None):
            Path(path).write_bytes(b'png')

        def locator(self, selector):
            assert selector == 'body'
            return Body()

    with login.runlog.recording('login') as log:
        login.runlog.snapshot(Shot(), 'login')
    for file in list(tmp_path.glob('*-login.png')):
        file.unlink()
    login.runlog.snapshot(Shot(), 'direct')  # login()을 기록 없이 직접 불러도 남는다
    assert list(tmp_path.glob('*-direct.png'))
    for text in (log.read_text(encoding='utf-8'), next(tmp_path.glob('*-direct.txt')).read_text(encoding='utf-8')):
        assert '멈춘 화면' in text and '홈택스 로그인' in text and 'secret' not in text
        for number in ('900101', '1234567', '67890', '5678', '1,234,000', 'someone@', '홍길동'):
            assert number not in text



# --- 머리글이 그려지기 전에 로그인 여부를 판정하지 않기 (2026-12-19 기록 20261219-203604-login) ---

class LateHeader:
    """확인할 때마다 0.25초가 지나는 화면. sequence[i]가 i번째 확인 때 보이는 머리글 글자다(끝나면 마지막 값)."""

    def __init__(self, sequence, clock):
        self.sequence, self.clock, self.i = sequence, clock, 0

    def frame(self, name):
        return None

    def wait_for_timeout(self, ms):
        self.i += 1
        self.clock[0] += ms / 1000

    def get_by_text(self, text, *, exact):
        shown = self.sequence[min(self.i, len(self.sequence) - 1)]
        return Control([], text, count=int(text == shown))


def header(monkeypatch, sequence, timeout=60):
    clock = [0.0]
    monkeypatch.setattr(login.time, 'monotonic', lambda: clock[0])
    return login.wait_header(LateHeader(sequence, clock), timeout=timeout), clock[0]


@pytest.mark.parametrize('shown, state', [('로그아웃', 'in'), ('로그인', 'out')])
def test_header_state_waits_until_the_header_is_drawn(monkeypatch, shown, state):
    state_seen, waited = header(monkeypatch, [''] * 8 + [shown])
    assert state_seen == state and waited >= 2 + login.HEADER_STABLE


def test_brief_logout_text_while_the_header_is_drawn_is_not_taken_as_logged_in(monkeypatch):
    # 2026-12-19 헤드리스 실측: 로그아웃 상태 첫 화면도 머리글이 그려지는 0.1초 동안 「로그아웃」이 보인다
    assert header(monkeypatch, [''] * 8 + ['로그아웃', '로그인'])[0] == 'out'


def test_header_state_gives_up_after_the_wait(monkeypatch):
    assert header(monkeypatch, ['없음'], timeout=5) == ('unknown', 5.0)
