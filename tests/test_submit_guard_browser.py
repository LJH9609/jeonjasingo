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
