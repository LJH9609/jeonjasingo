"""앞 검증의 결과나 다른 건의 제출 목록을 방금 올린 파일의 것으로 보지 않는지, 실제 Chrome(헤드리스 한 개)의 가짜
홈택스 화면에서 `validate` 전체 흐름으로 본다(2026-12-24 사고). 가상 자료만 쓰고 인터넷·홈택스에 접속하지 않는다.

Playwright가 없는 곳(CI)에서는 건너뛴다. 판정 규칙 자체는 test_hometax_guards·test_pre_submit_compare가 CI에서도 본다.
"""
from __future__ import annotations

import time
from contextlib import contextmanager, nullcontext

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

import fake_hometax  # noqa: E402
from hometax import checkpoint, conversion  # noqa: E402
from submit_guard import playwright_lock  # noqa: E402

FORMS = {"양도소득세": "양도소득세 예정신고서", "증여세": "증여세 기본세율 신고서", "상속세": "상속세 신고서"}
OTHER = {"name": "가상타인", "id": "700101-*******", "form": "상속세 신고서", "base": "144,000,000"}


def mine(tax="상속세", **changes):
    return {"name": "가상갑", "id": "900101-*******", "form": FORMS[tax], "base": "10,000,000"} | changes


@pytest.fixture(scope="module")
def browser():
    playwright_lock.install()
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # Chrome이 없으면 건너뛴다
            pytest.skip(f"Chrome을 띄우지 못했습니다: {type(exc).__name__}")
        yield browser
        browser.close()


@pytest.fixture
def run(browser, tmp_path, monkeypatch):
    """run(세목, 화면 설정) → validate 결과. 끝나면 제출 단추를 누르지 않았는지, 사본이 남지 않았는지 본다."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(checkpoint, "locked", nullcontext)
    monkeypatch.setattr(conversion, "MAIN_URL", "about:blank")
    monkeypatch.setattr(conversion, "UNCONFIRMED_WAIT", 1.5)
    monkeypatch.setattr(conversion, "OUR_ROW_WAIT", 0.6)
    sleep = time.sleep
    monkeypatch.setattr(conversion.time, "sleep", lambda seconds: sleep(seconds / 5))  # 화면을 보는 간격만 줄인다
    page = browser.new_page()
    page.route("**/*", lambda route: route.abort())

    @contextmanager
    def shown():
        yield page

    monkeypatch.setattr(conversion, "hometax_page", shown)

    def go(tax="상속세", **config):
        filing = fake_hometax.filing(tmp_path, tax)
        html = fake_hometax.html(**({"lines": 5, "rows": [mine(tax)]} | config))
        monkeypatch.setattr(conversion, "_open_conversion", lambda page, tax, filing=None: page.set_content(html))
        go.filing = filing
        page.goto("about:blank")  # 앞 화면의 타이머를 끊는다
        try:
            return conversion.validate(tax, filing)
        finally:
            assert "SUBMIT" not in (page.evaluate("window.hits || []"))
            assert not (checkpoint.root() / "upload").exists()

    go.page = page
    yield go
    page.close()


def saved_pair():
    return checkpoint.read().get("active")


@pytest.mark.parametrize("tax", list(FORMS))
def test_a_normal_filing_reaches_its_own_row(run, tax):
    [row] = run(tax)
    assert (row.name, row.tax_base, row.listed) == ("가상갑", 10_000_000, 1)
    assert saved_pair()["sha256"] == checkpoint.digest(run.filing) and "id_front" not in saved_pair()["row"]


def test_late_result_of_another_filing_is_not_ours(run):
    """가 사건: 늦게 그려진 다른 건의 통과 결과. 우리 건은 형식검증 오류다."""
    with pytest.raises(RuntimeError, match="형식검증 오류"):
        run(old={"name": "상속_가상타인.01", "lines": 9}, oldAt=200, mine={"bad": 8}, doneAt=900, rows=[OTHER])
    assert run.page.evaluate("window.hits") == ["verify"]  # 제출 목록으로 가지 않았다
    assert saved_pair() is None


def test_previous_error_with_the_same_name_is_not_ours(run):
    """나 사건: 이름이 같은 앞 건의 오류 결과. 우리 건은 통과한다."""
    [row] = run(old={"name": "20261224G101000.01", "lines": 33, "bad": 8}, oldAt=200, doneAt=900)
    assert row.name == "가상갑"


@pytest.mark.parametrize("old_at", [0, 200])
def test_same_name_and_same_line_count_waits_for_the_new_result(run, old_at):
    """이름도 줄 수도 같은 앞 결과(같은 파일을 다시 올린 경우 포함)가 먼저 있거나 늦게 그려진다."""
    old = {"name": "20261224G101000.01", "lines": 5}
    with pytest.raises(RuntimeError, match="형식검증 오류"):
        run(old=old, oldAt=old_at, mine={"bad": 3}, doneAt=900, rows=[OTHER])
    [row] = run(old=old, oldAt=old_at, doneAt=700)
    assert row.name == "가상갑"


def test_old_result_drawn_again_after_the_click_is_not_ours(run):
    with pytest.raises(RuntimeError, match="형식검증 오류"):
        run(oldAfterClick={"name": "20261224G101000.01", "lines": 5}, oldAfterClickAt=200, mine={"bad": 3}, doneAt=900)


@pytest.mark.parametrize("config, why", [
    ({"old": {"name": "20261224G101000.01", "lines": 5}, "never": True, "progress": False}, "다른 파일의 검증 결과"),
    ({"old": {"name": "20261224G101000.01", "lines": 5}, "never": True, "progress": False, "renameEarly": True},
     "앞 결과와 구별되지 않습니다"),
    ({"mine": {"lines": 6}}, "6줄인데 올린 파일은 5줄"),
])
def test_result_that_cannot_be_confirmed_stops(run, config, why):
    checkpoint.write({"active": {"sha256": "old"}, "history": {"old": {"status": "submitted"}}})
    with pytest.raises(RuntimeError, match=why):
        run(**config)
    assert "go" not in run.page.evaluate("window.hits")
    assert checkpoint.read() == {"history": {"old": {"status": "submitted"}}}  # 앞 짝만 지우고 제출 이력은 그대로


@pytest.mark.parametrize("tax", list(FORMS))
def test_list_with_only_another_filing_stops_and_leaves_the_screen(run, tax):
    with pytest.raises(RuntimeError, match="다릅니다"):
        run(tax, rows=[OTHER | {"form": FORMS[tax]}])
    assert saved_pair() is None
    assert run.page.get_by_text("상호(성명)").count() == 0  # 다른 건의 목록을 띄워 두지 않는다


def test_our_row_is_picked_among_others_and_missing_or_double_rows_stop(run):
    [row] = run(rows=[OTHER, mine()])
    assert row.name == "가상갑" and row.listed == 2 and "다른 신고 1건" in row.note
    for rows in ([OTHER, OTHER], [mine(), mine()], [OTHER, mine(status="제출")]):
        with pytest.raises(RuntimeError, match="자동 제출하지 않습니다"):
            run(rows=rows)
        assert saved_pair() is None


def test_our_row_drawn_after_the_old_list_is_found(run):
    [row] = run(rowsFirst=[OTHER], rowsAt=400, rows=[mine()])
    assert row.name == "가상갑" and row.listed == 1
