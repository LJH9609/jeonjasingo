"""실제 Chrome(헤드리스, 한 개)에 가짜 페이지를 띄워 Playwright 잠금을 본다. 인터넷·홈택스·위택스에 접속하지 않는다.

Playwright가 있는 시스템 Python에서 돈다(`py -m pytest tests/test_submit_guard_browser.py`). UI용 .venv에는 Playwright가
없어 건너뛴다.
"""
from __future__ import annotations

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

import submit_guard  # noqa: E402
from submit_guard import playwright_lock  # noqa: E402

PAGE = """<!doctype html><meta charset="utf-8"><body>
<input type="button" id="send" value="전자파일 제출하기" onclick="window.hits.push('send')">
<a href="#" id="go" onclick="window.hits.push('go');return false">제출하러 가기</a>
<button id="next" onclick="window.hits.push('next')">다음</button>
<div id="ask_wframe"><p>정상 변환된 신고서를 제출합니다. 제출하시겠습니까?</p>
  <input type="button" id="ask_wframe_btn_confirm" value="확인" onclick="window.hits.push('ask-ok')"></div>
<div id="warn" class="w2group"><p>확인이 필요한 (경고/안내) 메시지가 있습니다. [취소] 그대로 신고서를 제출</p>
  <input type="button" id="warn_ok" value="확인" onclick="window.hits.push('warn-ok')">
  <input type="button" id="warn_cancel" value="취소" onclick="window.hits.push('warn-cancel')"></div>
<div id="out_wframe"><p>로그아웃 하시겠습니까?</p>
  <input type="button" id="out_ok" value="확인" onclick="window.hits.push('logout')"></div>
<button id="confirm" onclick="window.hits.push(confirm('제출하시겠습니까?') ? 'confirmed' : 'refused')">보내기</button>
<script>window.hits = [];</script>"""


@pytest.fixture(scope="module")
def page():
    playwright_lock.install()
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # Chrome이 없으면 건너뛴다
            pytest.skip(f"Chrome을 띄우지 못했습니다: {type(exc).__name__}")
        try:
            page = browser.new_page()
            page.set_content(PAGE)
            yield page
        finally:
            browser.close()


def hits(page):
    return page.evaluate("window.hits")


def test_submit_buttons_are_locked_in_a_real_browser(page):
    for target in (page.locator("#send"), page.get_by_text("전자파일 제출하기"), page.locator("#ask_wframe_btn_confirm"),
                   page.locator("#warn_cancel")):
        with pytest.raises(submit_guard.SubmitBlocked):
            target.click(timeout=2000)
    with pytest.raises(submit_guard.SubmitBlocked):
        page.click("#send", timeout=2000)
    with pytest.raises(submit_guard.SubmitBlocked):
        page.locator("#send").press("Enter", timeout=2000)
    with pytest.raises(submit_guard.SubmitBlocked):
        page.locator("#send").dispatch_event("click")
    with pytest.raises(submit_guard.SubmitBlocked):
        page.locator("#send").element_handle().click(timeout=2000)
    assert hits(page) == []


def test_verification_buttons_and_logout_still_work(page):
    page.evaluate("window.hits = []")
    page.get_by_text("제출하러 가기").click(timeout=2000)
    page.locator("#next").click(timeout=2000)
    page.locator("#warn_ok").click(timeout=2000)  # 경고 창의 [확인]은 경고 목록 보기
    page.locator("#out_ok").click(timeout=2000)
    assert hits(page) == ["go", "next", "warn-ok", "logout"]


def test_submit_confirm_dialog_is_not_accepted_without_the_user(page):
    page.evaluate("window.hits = []")
    errors = []

    def on_dialog(dialog):
        try:
            dialog.accept()
        except submit_guard.SubmitBlocked as exc:
            errors.append(exc)
            dialog.dismiss()
    page.once("dialog", on_dialog)
    page.locator("#confirm").click(timeout=2000)
    assert errors and hits(page) == ["refused"]


def test_user_yes_unlocks_only_inside_the_block(page, user_says_yes):
    page.evaluate("window.hits = []")
    with submit_guard.user_approved("시험 제출"):
        page.locator("#send").click(timeout=2000)
    with pytest.raises(submit_guard.SubmitBlocked):
        page.locator("#send").click(timeout=2000)
    assert hits(page) == ["send"]


# --- 누를 요소가 없을 때(2026-12-19 Chrome 재시작 직후 머리글 「로그인」을 못 찾고 「제출 단추일 수 있음」으로 멈춤) ---

LATE = """<!doctype html><meta charset="utf-8"><body>
<a id="hidden_login" style="display:none" onclick="window.hits.push('hidden')">로그인</a>
<script>window.hits = [];
setTimeout(() => { const b = document.createElement('input'); b.type = 'button'; b.id = 'late_send';
  b.value = '신고서 제출하기'; b.onclick = () => window.hits.push('late'); document.body.appendChild(b); }, 300);
</script>"""


def test_missing_element_is_not_found_not_a_submit_lock(page):
    page.set_content(LATE)
    target = page.get_by_text("로그인", exact=True).filter(visible=True).first
    with pytest.raises(playwright_lock.TargetNotFound) as found:
        target.click(timeout=1000, no_wait_after=True)
    assert not isinstance(found.value, submit_guard.SubmitBlocked)
    assert "로그인" in str(found.value)


def test_submit_button_that_appears_late_is_still_locked(page):
    page.set_content(LATE)
    with pytest.raises(submit_guard.SubmitBlocked):
        page.locator("#late_send").click(timeout=3000)
    with pytest.raises(submit_guard.SubmitBlocked):  # 여러 개라 하나로 못 읽는 경우도 계속 막는다
        page.set_content(PAGE + '<input type="button" value="전자파일 제출하기">')
        page.get_by_text("전자파일 제출하기").click(timeout=1000)
    assert hits(page) == []


HOME = """<!doctype html><meta charset="utf-8"><body><div id="header"><a style="display:none">로그인</a></div>"""
READY = """<!doctype html><meta charset="utf-8"><body>
<a id="mf_wfHeader_group1503" href="javascript:void(0)" onclick="document.getElementById('box').style.display='block'">로그인</a>
<div id="box" style="display:none"><a role="button" onclick="document.getElementById('ids').style.display='block'">아이디 로그인</a>
<div id="ids" style="display:none"><input id="x_iptUserId"><input id="x_iptUserPw" type="password">
<button onclick="window.done = true">로그인</button></div></div>"""


def test_login_reopens_the_first_screen_when_the_header_is_missing(page, monkeypatch, capsys):
    """가짜 홈택스(page.route로 가로챔, 인터넷 접속 없음): 첫 화면에 머리글이 없으면 한 번 새로 열고 이어 간다."""
    from hometax import login
    served = []

    def fake(route):
        url = route.request.url
        if not url.startswith("https://hometax.go.kr/"):
            return route.abort()
        served.append(url)
        route.fulfill(content_type="text/html; charset=utf-8", body=HOME if len(served) == 1 else READY)
    page.route("**/*", fake)
    monkeypatch.setattr(login, "HEADER_WAIT", 1.0)
    try:
        page.goto(login.MAIN_URL)
        login._open_id_login(page, "synthetic-user", "synthetic-password")
        assert served == [login.MAIN_URL] * 2 and page.evaluate("window.done === true")
        assert "첫 화면을 새로 엽니다" in capsys.readouterr().out
    finally:
        page.unroute("**/*")


LOGGED_OUT_FLICKER = """<!doctype html><meta charset="utf-8"><body><div id="hd"></div>
<script>setTimeout(() => { document.getElementById('hd').innerHTML = '<a id="mf_wfHeader_group1503">로그아웃</a>';
  setTimeout(() => { document.getElementById('mf_wfHeader_group1503').textContent = '로그인'; }, 100); }, 800);</script>"""
LOGGED_IN_LATE = """<!doctype html><meta charset="utf-8"><body><div id="hd"></div>
<script>setTimeout(() => { document.getElementById('hd').innerHTML =
  '<span>가상사용자</span> <a>회원정보조회</a> <a id="mf_wfHeader_group1503">로그아웃</a>'; }, 1500);</script>"""


def test_logged_in_header_drawn_late_is_not_taken_as_logged_out(page, monkeypatch):
    """이미 로그인된 화면의 머리글이 늦게 그려져도 「이미 로그인」으로 끝내고 아무것도 누르지 않는다(2026-12-19)."""
    from contextlib import contextmanager

    from hometax import login

    @contextmanager
    def fake_hometax():
        yield page

    page.set_content(LOGGED_IN_LATE)
    monkeypatch.setattr(login, "hometax_page", fake_hometax)
    monkeypatch.setattr(login.credentials, "load", lambda **kw: ("synthetic-user", "synthetic-password"))
    monkeypatch.setattr(login, "_enter_id_login", lambda *a: pytest.fail("로그인 상태에서 아이디 로그인을 시작함"))
    assert login.login() == "이미 로그인되어 있습니다."


def test_logout_text_flashing_while_the_header_is_drawn_is_read_as_logged_out(page):
    """홈택스 첫 화면처럼 머리글이 잠깐 「로그아웃」으로 그려졌다가 「로그인」으로 바뀌면 로그아웃 상태다(2026-12-19 실측)."""
    from hometax import login
    page.set_content(LOGGED_OUT_FLICKER)
    assert login.wait_header(page, timeout=10) == "out"
