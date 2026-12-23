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


@pytest.fixture(scope="module")
def server():
    with fake_hometax.server() as httpd:
        yield httpd


@pytest.fixture
def run(browser, server, tmp_path, monkeypatch):
    """run(세목, 신고 파일 값, 화면 설정) → validate 결과. 끝나면 제출 단추를 누르지 않았는지, 원래 이름으로 올렸는지, 사본이
    남지 않았는지 본다."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(checkpoint, "locked", nullcontext)
    monkeypatch.setattr(conversion, "MAIN_URL", "about:blank")
    monkeypatch.setattr(conversion, "HOMETAX_HOST", "127.0.0.1")
    monkeypatch.setattr(conversion, "UNCONFIRMED_WAIT", 1.5)
    monkeypatch.setattr(conversion, "LIST_WAIT", 1.2)
    monkeypatch.setattr(conversion, "QUIET_WAIT", 2)
    sleep = time.sleep
    monkeypatch.setattr(conversion.time, "sleep", lambda seconds: sleep(seconds / 5))  # 화면을 보는 간격만 줄인다
    page = browser.new_page()
    page.route(lambda url: not url.startswith(server.url), lambda route: route.abort())

    @contextmanager
    def shown():
        yield page

    monkeypatch.setattr(conversion, "hometax_page", shown)

    def go(tax="상속세", file=None, **config):
        filing = go.filing = fake_hometax.filing(tmp_path, tax, **(file or {}))
        before = {path for path in tmp_path.rglob("*") if path.is_file()}
        server.page = fake_hometax.html(**({"lines": 5, "rows": [mine(tax)]} | config))
        monkeypatch.setattr(conversion, "_open_conversion", lambda page, tax, filing=None: page.goto(server.url))
        page.goto("about:blank")
        try:
            return conversion.validate(tax, filing)
        finally:
            assert "SUBMIT" not in page.evaluate("window.hits || []")
            assert page.evaluate("window.uploaded || ''") in ("", filing.name)
            left = {path for path in tmp_path.rglob("*") if path.is_file()} - before
            assert {path.name for path in left} <= {"automation.json"}  # 신고 파일의 사본을 만들지 않는다

    go.page, go.folder = page, tmp_path
    yield go
    page.close()


def saved_pair():
    return checkpoint.read().get("active")


@pytest.mark.parametrize("tax", list(FORMS))
def test_a_normal_filing_reaches_its_own_row(run, tax):
    [row] = run(tax)
    assert (row.name, row.tax_base, row.listed) == ("가상갑", 10_000_000, 1)
    assert run.page.evaluate("window.uploaded") == run.filing.name  # 국세청 규격 이름 그대로
    assert saved_pair()["sha256"] == checkpoint.digest(run.filing) and "id_front" not in str(saved_pair())


@pytest.mark.parametrize("tax, file, row", [
    ("양도소득세", {"detail": "02", "tax_base": 0, "period": "202512"}, {"type": "수정신고", "base": "0", "period": "2025년12월"}),
    ("양도소득세", {"kind": "01"}, {"kind": "확정", "form": "양도소득세 확정신고서"}),
    ("증여세", {"detail": "03"}, {"type": "기한후신고", "name": "가*갑"}),
    ("상속세", {"heir_rrn": "8002021000013"}, {"name": "가상상속 외 2명", "id": "800202-*******"}),
])
def test_other_normal_filings_are_not_blocked(run, tax, file, row):
    """수정·기한후·확정, 0원, 가려진 이름(앞자리는 보임), 공동상속."""
    [found] = run(tax, file, rows=[mine(tax, **row)])
    assert found.listed == 1 and saved_pair()


@pytest.mark.parametrize("tax, file, row", [
    # 과세표준 0원인 12월 정기 파일에 같은 사람의 1월 수정신고
    ("양도소득세", {"tax_base": 0, "period": "202512"}, {"type": "수정신고", "base": "0"}),
    ("양도소득세", {"tax_base": 0, "period": "202512"}, {"base": "0"}),
    ("증여세", {"tax_base": 0}, {"type": "기한후신고", "base": "0"}),
    # 앞자리 없이 성 한 글자와 0원만 같다
    ("증여세", {"tax_base": 0}, {"name": "가**", "id": "*************", "base": "0"}),
])
def test_another_filing_that_only_looks_alike_stops(run, tax, file, row):
    with pytest.raises(RuntimeError, match="다릅니다|확인하지 못했습니다"):
        run(tax, file, rows=[mine(tax, **row)])
    assert saved_pair() is None and run.page.get_by_text("상호(성명)").count() == 0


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
    ({"old": {"name": "20261224G101000.01", "lines": 5}, "never": True, "progress": False},
     "앞 결과와 구별되지 않습니다"),
    ({"old": {"name": "상속_가상타인.01", "lines": 5}, "never": True, "progress": False}, "다른 파일의 검증 결과"),
    ({"old": {"name": "20261224G101000.01", "lines": 5}, "never": True, "progress": False, "renameEarly": True},
     "앞 결과와 구별되지 않습니다"),
    ({"mine": {"lines": 6}}, "6줄인데 올린 파일은 5줄"),
    ({"old": {"name": "20261224G101000.01", "lines": 5}, "stuck": True}, "요청이 안 끝남.*누르지 않고 멈췄습니다.*고쳐야"),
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


@pytest.mark.parametrize("config, why", [
    ({"total": 4}, "전체 4건, 읽은 줄 1건"),                                  # 다음 쪽에 더 있다
    ({"rows": [mine(), OTHER | {"base": "?"}]}, "전체 2건, 읽은 줄 1건"),       # 읽지 못한 줄이 있다
])
def test_list_that_is_not_fully_read_stops(run, config, why):
    with pytest.raises(RuntimeError, match=why):
        run(**config)
    assert saved_pair() is None


def test_row_that_appears_late_is_counted(run):
    [row] = run(rowsFirst=[mine()], rowsAt=150, rows=[mine(), OTHER])
    assert row.listed == 2


# ---- 제출 대기: 대조 뒤나 기다리는 동안 목록이 바뀐다 ----

DRAW = "([rows, total]) => draw(rows, total)"


def wait(run, monkeypatch, rows=None, total=0, cancel=False, at=3):
    """제출 대기를 돌리며 at번째 살필 때 목록을 rows로 바꾼다. cancel이면 바로 뒤에 취소한다."""
    looks = []

    def requested():
        looks.append(1)
        if len(looks) == at and rows is not None:
            run.page.evaluate(DRAW, [rows, total])
        return cancel and len(looks) >= at

    monkeypatch.setattr(checkpoint, "cancel_requested", requested)
    try:
        return conversion.wait_for_user_submit(run.filing, run.folder, timeout=2, poll=0.25)
    finally:
        assert "SUBMIT" not in (run.page.evaluate("window.hits || []"))


def history():
    return checkpoint.read().get("history", {})


def test_list_that_grew_before_the_wait_stops_without_a_record(run, monkeypatch, capsys):
    run()
    run.page.evaluate(DRAW, [[mine(), OTHER], 0])
    with pytest.raises(RuntimeError, match="다른 신고가 함께"):
        wait(run, monkeypatch)
    assert "STEP 제출 대기" not in capsys.readouterr().out and not history()
    assert run.page.url == "about:blank"


def test_list_that_grew_during_the_wait_is_told_and_stops(run, monkeypatch, capsys):
    run()
    with pytest.raises(RuntimeError, match="기다리는 동안 제출 목록이 바뀌어"):
        wait(run, monkeypatch, [mine(), OTHER])
    out = capsys.readouterr().out
    assert "대조 제출 목록" in out.split("STEP 제출 대기")[1] and "다름" in out.split("STEP 제출 대기")[1]
    assert run.page.url == "about:blank"  # 두 건을 함께 제출할 수 있는 화면을 남기지 않는다
    assert not history()  # 우리 건이 끝까지 읽은 목록에 「미제출」로 있어 되돌렸다


def test_list_replaced_by_another_filing_during_the_wait_needs_a_check(run, monkeypatch):
    run()
    with pytest.raises(checkpoint.NeedsCheck, match="기다리는 동안"):
        wait(run, monkeypatch, [OTHER])
    assert history()[checkpoint.digest(run.filing)]["status"] == "submitting" and run.page.url == "about:blank"


@pytest.mark.parametrize("rows, total, released", [
    ([OTHER], 4, False),                # 다른 고객 한 줄만 보이고 전체는 4건
    ([OTHER], 0, False),
    ([mine()], 4, False),               # 우리 건이 보여도 목록을 다 읽지 못했다
    ([mine(status="제출")], 0, False),
    ([mine()], 0, True),
])
def test_cancel_gives_the_file_back_only_when_our_row_is_unsubmitted(run, monkeypatch, rows, total, released):
    run()
    with pytest.raises(RuntimeError, match="취소했습니다") as caught:
        wait(run, monkeypatch, rows, total, cancel=True)
    assert isinstance(caught.value, checkpoint.NeedsCheck) is not released
    assert (checkpoint.digest(run.filing) not in history()) is released


def submitted_by_user(run, monkeypatch, script, **options):
    """기다리는 동안 사용자가 한 일(script)을 흉내 낸 뒤 취소한다."""
    run()
    looks = []

    def requested():
        looks.append(1)
        if len(looks) == 2:
            run.page.evaluate(script)
        return len(looks) >= 2

    monkeypatch.setattr(checkpoint, "cancel_requested", requested)
    return conversion.wait_for_user_submit(run.filing, run.folder, timeout=5, poll=0.25)


@pytest.mark.parametrize("script", [
    # 확인을 눌러 알림은 닫혔고 요청이 가는 중이다. 목록은 아직 그대로 「미제출」이다
    "() => { popup(() => answer(4000, () => 0)); document.getElementById('p1_wframe_btn_confirm').click(); }",
    "() => { popup(); document.getElementById('p1_wframe_btn_confirm').click(); }",  # 누른 흔적만 있다
    "() => { answer(4000, () => 0); }",                                             # 가고 있는 요청만 있다
    "() => popup()",                                                                # 확인 창이 떠 있다
])
def test_cancel_while_a_submission_may_be_under_way_needs_a_check(run, monkeypatch, script):
    with pytest.raises(checkpoint.NeedsCheck, match="취소했습니다"):
        submitted_by_user(run, monkeypatch, script)
    assert history()[checkpoint.digest(run.filing)]["status"] == "submitting"
    assert run.page.get_by_text("상호(성명)").count() == 1  # 가고 있는 제출을 끊지 않게 화면을 옮기지 않는다
    run.page.evaluate("() => { window.freed = false; window.addEventListener('click', () => window.freed = true); "
                      "document.getElementById('list').click(); }")
    assert run.page.evaluate("window.freed")  # 클릭을 막아 둔 채 끝내지 않는다


def test_list_change_after_the_user_confirmed_does_not_move_the_screen(run, monkeypatch, capsys):
    """확인을 누른 뒤 목록이 바뀌는 것은 제출이 넘어가는 중일 수 있다. 화면을 옮겨 끊지 않는다."""
    run()
    run.page.evaluate("() => { popup(); document.getElementById('p1_wframe_btn_confirm').click(); }")
    with pytest.raises(checkpoint.NeedsCheck, match="접수 완료 화면을 보지 못했습니다"):
        wait(run, monkeypatch, [mine(), OTHER])
    assert "대조 제출 목록" in capsys.readouterr().out and run.page.url != "about:blank"


@pytest.mark.parametrize("row, field", [({"base": "?"}, "과세표준"), ({"type": " "}, "신고유형"), ({"name": " "}, "상호")])
def test_list_with_no_readable_row_names_the_field_without_values(run, monkeypatch, row, field):
    monkeypatch.setattr(conversion._open_pending, "__defaults__", (10, 0.6))
    with pytest.raises(RuntimeError, match="한 줄도 읽지 못해") as caught:
        run(rows=[mine(**row)])
    text = str(caught.value)
    assert f"읽지 못한 칸: {field}" in text and "가상갑" not in text and "900101" not in text
    assert run.page.url == "about:blank" and saved_pair() is None


def test_what_was_seen_is_left_in_the_run_record(run, capsys):
    """첫 실제 검증에서 원인을 바로 알 수 있게, 통과해도 멈춰도 까닭을 나눠 남긴다."""
    old = {"name": "20261224G101000.01", "lines": 5}
    run(old=old)
    assert "진행 표시 봄 예 · 완료 글 없는 화면 봄 예" in capsys.readouterr().out
    with pytest.raises(RuntimeError):
        run(old=old, never=True, progress=False)
    out = capsys.readouterr().out
    assert "까닭: 앞 결과와 구별되지 않습니다: 진행 표시를 못 봄, 앞의 완료 글이 안 사라짐" in out
    with pytest.raises(RuntimeError):
        run(old=old, stuck=True)
    out = capsys.readouterr().out
    assert "까닭: 요청이 안 끝남" in out and "안 끝난 요청 1건(/answer)" in out


def test_undisturbed_wait_runs_to_its_end(run, monkeypatch, capsys):
    run()
    with pytest.raises(TimeoutError, match="다시 진행할 수 있습니다"):
        wait(run, monkeypatch)
    assert "대조 제출 목록" not in capsys.readouterr().out and not history()
