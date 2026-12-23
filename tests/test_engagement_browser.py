"""수임동의 신청의 화면 단계를 실제 Chrome(헤드리스, 한 개)과 가짜 홈택스 화면으로 본다. 인터넷에 접속하지 않는다.

가짜 화면은 코드의 「미실측 화면 요소」를 그대로 흉내 낸 것이라, 통과해도 실제 홈택스 화면이 같다는 뜻이 아니다.
사용자가 누르는 일은 화면 안 스크립트가 대신한다. Playwright가 없는 곳(CI)에서는 건너뛴다.
"""
from __future__ import annotations

import contextlib
import json
import types

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

import submit_guard  # noqa: E402
from hometax import checkpoint, engagement as e, runlog  # noqa: E402
from submit_guard import certificate, playwright_lock  # noqa: E402
from test_engagement import NAME, RRN, make_files, raw  # noqa: E402

SEND = """function send(action) { window.pressed = (window.pressed || 0) + 1;
  fetch('/wqAction.do?actionId=' + action, {method: 'POST', body: 'x'}); }"""
REGISTER = f"""<!doctype html><meta charset="utf-8"><body>
<label><input type="radio" name="k" onclick="document.getElementById('f').style.display='block'">비사업자</label>
<div id="f" style="display:none"><input title="성명"><input title="주민등록번호 앞자리">
<input type="password" title="주민등록번호 뒷자리"><button id="go" onclick="send('{e.REGISTER_ACTION}')">등록하기</button></div>
<script>{SEND}
USER</script>"""
FORM = f"""<!doctype html><meta charset="utf-8"><body><h2>HEADING</h2>
<input title="의뢰인 주민등록번호"><input type="password" title="의뢰인 주민등록번호 뒷자리"><input title="의뢰인 성명">
<button onclick="window.checked = 1; AFTER_CHECK">확인</button>
<table>ROWS</table><button id="go" onclick="send('{e.APPLY_ACTION}')">신청하기</button>
<script>{SEND}
USER</script>"""
ROW = """<tr><th>{}</th><td><button onclick="this.nextElementSibling.click()">파일선택</button><input type="file"
 style="display:none" onchange="this.nextElementSibling.textContent = this.files[0].name"><span class="up"></span></td></tr>"""
PRESS_REGISTER = """setInterval(() => { const b = document.querySelector("input[title='성명']");
  if (b.value && !window.pressed) setTimeout(() => window.pressed || document.getElementById('go').click(), 700); }, 200);"""
PRESS_APPLY = """setInterval(() => { const n = [...document.querySelectorAll('.up')].filter(s => s.textContent).length;
  if (n === 3 && !window.pressed) setTimeout(() => window.pressed || document.getElementById('go').click(), 800); }, 200);"""
HOME = "<!doctype html><meta charset='utf-8'><body>첫 화면"


@pytest.fixture(scope="module")
def browser():
    playwright_lock.install()
    with sync_api.sync_playwright() as p:
        try:
            chrome = p.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:
            pytest.skip(f"Chrome을 띄우지 못했습니다: {type(exc).__name__}")
        try:
            yield chrome
        finally:
            chrome.close()


@pytest.fixture
def site(browser, tmp_path, monkeypatch):
    """가짜 홈택스. register·form은 화면, replies는 요청 이름별 응답(None이면 답하지 않음), posts는 받은 요청."""
    page = browser.new_page()
    site = types.SimpleNamespace(
        page=page, posts=[], opened=[], files=make_files(tmp_path), labels=list(e.SLOTS), heading="신규 수임 신청",
        after_check="", register_user=PRESS_REGISTER, form_user=PRESS_APPLY, register_html=REGISTER,
        replies={e.REGISTER_ACTION: {"result": "S", "msg": "등록이 완료되었습니다."},
                 e.APPLY_ACTION: {"result": "S", "msg": ""}})

    def serve(route):
        url = route.request.url
        if not url.startswith("https://hometax.go.kr/"):
            return route.abort()
        if "actionId=" in url:
            action = url.split("actionId=")[1]
            site.posts.append(action)
            reply = site.replies[action]
            if reply is None:
                return route.abort()
            return route.fulfill(content_type="application/json; charset=utf-8", body=json.dumps({"resultMsg": reply}))
        site.opened.append(url)
        if "register" in url:
            body = site.register_html.replace("USER", site.register_user)
        elif "tm3lIdx=" in url:
            body = (FORM.replace("ROWS", "".join(ROW.format(label) for label in site.labels))
                    .replace("HEADING", site.heading).replace("AFTER_CHECK", site.after_check)
                    .replace("USER", site.form_user))
        else:
            body = HOME
        route.fulfill(content_type="text/html; charset=utf-8", body=body)
    page.route("**/*", serve)

    @contextlib.contextmanager
    def fake_page():
        yield page
    monkeypatch.setattr(e, "hometax_page", fake_page)
    monkeypatch.setattr(e, "REGISTER_URL", "https://hometax.go.kr/register")
    monkeypatch.setattr(e, "SCREEN_WAIT", 2.0)
    monkeypatch.setattr(e, "UPLOAD_WAIT", 3.0)
    monkeypatch.setattr(e, "NOTICE_WAIT", 1.0)
    monkeypatch.setattr(e, "USER_WAIT", 8.0)  # 멈춰야 할 시험이 멈추지 않아도 30분을 기다리지 않는다
    monkeypatch.setattr(e, "CHECK_WAIT", 0.3, raising=False)
    monkeypatch.setattr(e, "KEY_DELAY", 0, raising=False)
    monkeypatch.setattr(e.c, "_login_or_raise", lambda: None)
    monkeypatch.setattr(checkpoint, "locked", contextlib.nullcontext)
    monkeypatch.setattr(certificate, "confirm_before_submit", lambda name: "확인함")
    site.run = lambda **more: e.engage(e.parse_request(raw(site.files, **more)))
    yield site
    page.close()


def uploaded(page):
    return page.locator(".up").all_inner_texts()


def test_fills_attaches_and_waits_for_the_users_two_clicks(site, tmp_path, capsys):
    site.labels = [e.AGENT_ID, "의뢰인 신분증 사본", "세무대리 수임동의서"]  # 줄 순서가 아니라 줄 이름으로 짝짓는다
    with runlog.recording("engagement") as log:
        result = site.run()
    assert result["status"] == e.ACCEPTED, result
    assert site.posts == [e.REGISTER_ACTION, e.APPLY_ACTION]
    assert uploaded(site.page) == ["agent.png", "id.jpg", "consent.pdf"]
    assert site.page.locator("input[title='의뢰인 성명']").input_value() == NAME
    # 끝나면 화면에 주민등록번호를 남기지 않고, 출력·기록에도 없다
    assert site.page.locator("input[title*='주민등록번호']").first.input_value() == ""
    for text in (capsys.readouterr().out, log.read_text(encoding="utf-8")):
        assert "900101" not in text and "1234567" not in text and "consent.pdf" not in text
    assert not list(checkpoint.root().rglob("*.png"))


def test_program_itself_never_presses_the_users_buttons(site, monkeypatch):
    """사용자가 아무것도 누르지 않으면 요청이 하나도 나가지 않고, 다시 진행할 수 있게 끝난다."""
    monkeypatch.setattr(e, "USER_WAIT", 1.5)
    site.register_user = site.form_user = ""
    with pytest.raises(e.NotPressed):
        site.run()
    with pytest.raises(e.NotPressed):
        site.run(registered=True)
    assert site.posts == []
    assert site.page.url == e.MAIN_URL  # 뒤늦게 누르지 못하게 첫 화면으로 옮겼다


def test_apply_register_and_cancel_buttons_are_locked_even_with_approval(site, user_says_yes):
    site.page.set_content("<button>신청하기</button><button>등록</button><button>기존 수임 해지</button>"
                          "<button title='주민등록번호 확인'>확인</button>")
    with submit_guard.user_approved("시험"):
        for index in range(3):
            with pytest.raises(submit_guard.SubmitBlocked):
                e._press(site.page.locator("button").nth(index))
    e._press(site.page.locator("button").nth(3))
    with pytest.raises(submit_guard.SubmitBlocked):  # 공통 잠금도 「신청하기」를 막는다
        site.page.get_by_text("신청하기").click(timeout=2000)


@pytest.mark.parametrize("change, told", [
    ({"register_html": REGISTER.replace("비사업자", "다른 구분")}, "비사업자 선택"),
    ({"register_html": REGISTER.replace('title="성명"', 'title="이름"')}, "등록 성명"),
])
def test_unknown_register_screen_stops_without_a_request(site, change, told):
    vars(site).update(change, register_user="")
    with pytest.raises(e.ScreenChanged, match=told):
        site.run()
    assert site.posts == []


@pytest.mark.parametrize("change, told", [
    ({"labels": ["서류1", "서류2", "서류3"]}, "첨부 칸"),
    ({"labels": list(e.SLOTS[:2])}, "첨부 칸"),
    ({"heading": "기존 수임 해지 후 등록"}, "해지"),
    ({"after_check": "document.body.insertAdjacentHTML('beforeend', '<p>보안문자를 입력하세요</p>')"}, "보안문자"),
    ({"after_check": "alert('처음 보는 안내')"}, "처음 보는 안내"),
    ({"after_check": "window.open('about:blank')"}, "새 창"),
])
def test_unexpected_form_screen_stops_before_the_users_turn(site, change, told):
    vars(site).update(change, form_user="")
    with pytest.raises(RuntimeError, match=told):
        site.run(registered=True)
    assert site.posts == [] and not any(uploaded(site.page))
    assert e.read_store().get("history", {}) == {}  # 사용자가 누를 차례 전이라 「결과 모름」이 아니다


def test_request_without_an_answer_is_unknown_and_blocks_a_second_try(site, monkeypatch):
    monkeypatch.setattr(e, "REPLY_WAIT", 1.0)
    site.replies[e.APPLY_ACTION] = None
    assert site.run(registered=True)["status"] == e.UNKNOWN
    assert site.run(registered=True)["status"] == e.UNKNOWN
    assert site.posts == [e.APPLY_ACTION]


def test_existing_engagement_stops_and_only_the_users_choice_opens_the_other_form(site):
    site.replies[e.APPLY_ACTION] = {"result": "F", "code": e.EXISTING_CODE, "msg": "기존 수임"}
    assert site.run(registered=True)["status"] == e.CHOICE
    assert "0612080000" in site.opened[-2] and site.page.url == e.MAIN_URL  # 거절된 신청서는 남겨 두지 않는다
    site.heading, site.replies[e.APPLY_ACTION] = "기존 수임 해지 후 등록", {"result": "S"}
    assert site.run(replace=True)["status"] == e.ACCEPTED
    assert "0612100000" in site.page.url


def test_rejection_message_hides_numbers(site):
    site.replies[e.REGISTER_ACTION] = {"result": "F", "msg": f"처음 보는 거절 {RRN[:6]}-{RRN[6:]}"}
    result = site.run()
    assert result["status"] == e.REJECTED and "처음 보는 거절" in result["message"]
    assert "900101" not in result["message"] and "1234567" not in result["message"]


def test_waits_for_the_user_to_open_the_register_screen(site, monkeypatch, capsys):
    """등록 화면 주소를 모를 때: 첫 화면에서 기다렸다가 사용자가 연 화면을 알아보고 채운다."""
    monkeypatch.setattr(e, "REGISTER_URL", "")
    find, tries = e._find, []

    def user_opens_it(page, name):
        tries.append(name)
        if len(tries) == 2:
            page.goto("https://hometax.go.kr/register?tmIdx=06&tm3lIdx=0612345678&nm=secret")
        return find(page, name)
    monkeypatch.setattr(e, "_find", user_opens_it)
    assert site.run()["status"] == e.ACCEPTED
    out = capsys.readouterr().out
    assert "메뉴 코드 tmIdx=06 tm3lIdx=0612345678)" in out  # 첫 실제 신청 때 REGISTER_URL을 채울 단서
    assert "secret" not in out and "hometax.go.kr" not in out


# --- PR 16 검토 반영 ---

def test_more_than_one_match_by_any_way_is_not_found(site):
    site.page.set_content("<input title='대표자 주민등록번호 앞자리'><input title='주민등록번호 앞자리'>"
                          "<input id='third' aria-label='주민등록번호'>")
    assert e._find(site.page, "등록 주민등록번호 앞자리") is None
    site.page.set_content("<input title='주민등록번호 앞자리'><input aria-label='주민등록번호'>")  # 방법마다 하나씩이어도 둘이다
    assert e._find(site.page, "등록 주민등록번호 앞자리") is None
    site.page.set_content("<input title='의뢰인 성명'>")  # 두 방법이 같은 칸을 찾은 것은 하나다
    assert e._find(site.page, "의뢰인 성명") is not None


@pytest.mark.parametrize("heading, told", [
    ("</h2><div>기존 세무대리인 수임 해지 후 등록 신청</div><h2>", "해지"),
    ("신규 수임 신청</h2><div>기존 수임 해지</div><h2>", "해지"),
    ("세무대리정보 이용 신청", "제목"),
    ("</h2><a>신규 수임 신청</a><button>신규 수임</button><h2>", "제목"),
])
def test_form_is_not_filled_unless_it_is_surely_the_new_one(site, heading, told):
    site.heading, site.form_user = heading, ""
    with pytest.raises(e.ScreenChanged, match=told):
        site.run(registered=True)
    assert site.page.evaluate("[...document.querySelectorAll('input')].every(i => !i.value) && !window.checked")
    assert site.posts == []


NOTICE = """setInterval(() => { const n = [...document.querySelectorAll('.up')].filter(s => s.textContent).length;
  if (n === 3 && !window.told) { window.told = 1; setTimeout(() => { SENDdocument.body.insertAdjacentHTML('beforeend',
  '<div id="n_wframe">서류를 확인하세요. 신청할 수 없습니다.<input type="button" id="n_wframe_btn_confirm" value="확인"></div>');
  }, 800); } }, 200);"""


def test_rejection_shown_only_on_screen_leaves_no_filled_form_behind(site):
    site.form_user = NOTICE.replace("SEND", "")
    assert site.run(registered=True)["status"] == e.REJECTED
    assert site.page.url == e.MAIN_URL and site.page.locator("#go").count() == 0  # 이어서 누를 신청서가 없다
    assert site.posts == []


@pytest.mark.parametrize("action, reply", [(e.APPLY_ACTION, None), ("OTHER", {"result": "S"})])
def test_rejection_on_screen_is_unknown_once_any_request_went_out(site, monkeypatch, action, reply):
    monkeypatch.setattr(e, "REPLY_WAIT", 1.0)
    site.replies[action] = reply
    site.form_user = NOTICE.replace("SEND", f"send('{action}');")
    assert site.run(registered=True)["status"] == e.UNKNOWN
    assert site.run(registered=True)["status"] == e.UNKNOWN and site.posts == [action]


def test_rejected_reply_also_leaves_no_filled_form_behind(site):
    site.replies[e.APPLY_ACTION] = {"result": "F", "msg": "서류를 확인하세요"}
    assert site.run(registered=True)["status"] == e.REJECTED
    assert site.page.url == e.MAIN_URL
