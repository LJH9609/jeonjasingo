from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from fake_hometax import body, filing as made_filing
from hometax import conversion
from hometax import checkpoint


def test_wetax_file_cannot_be_uploaded_as_hometax_even_with_same_form_code(tmp_path):
    filing = tmp_path / "local.Y13"
    filing.write_bytes(b"01C116300" + b" " * 200)
    with pytest.raises(RuntimeError, match=".01"):
        conversion.check_file("양도소득세", filing)


def _looks(monkeypatch, before, *bodies, notice=None):
    """「파일검증하기」를 누른 뒤 본문이 bodies 차례로 보일 때의 마지막 판정(마지막 본문은 여러 번 본다)."""
    monkeypatch.setattr(conversion, "_in_progress", lambda page: "진행중" in page.text)
    monkeypatch.setattr(conversion, "_confirm_notice", notice or (lambda *args: False))
    watch = conversion._Validation(Path("synthetic_0a1b2c3d.01"), 5, before,
                                   SimpleNamespace(idle=lambda: True, answered=True))
    result = None
    for text in [*bodies, *[bodies[-1]] * conversion.STABLE_POLLS]:
        page = SimpleNamespace(text=text, inner_text=lambda text=text: text)
        page.locator = lambda selector, page=page: page
        result = watch.look(page)
    return result


OURS = "synthetic_0a1b2c3d.01"


def test_old_validation_does_not_become_new_just_because_time_passed(monkeypatch):
    old = body("synthetic.01")
    assert _looks(monkeypatch, old, old, body("synthetic.01", clock="12:00")) is None
    monkeypatch.setattr(conversion, "UNCONFIRMED_WAIT", -1)  # 앞 결과만 계속 떠 있으면 성공이 아니라 멈춤이다
    with pytest.raises(RuntimeError, match="확인하지 못해 멈췄습니다.*다른 파일의 검증 결과"):
        _looks(monkeypatch, old, old)


def test_previous_file_done_text_is_not_taken_as_this_file_result(monkeypatch):
    # 2026-10-30 실측: 앞 파일(가상일) 검증 완료 화면에 다음 파일(가상이) 이름만 올라가자 바로 완료로 판정했다.
    before = body("가상일.01")
    assert _looks(monkeypatch, before, body("가상일.01", slot=OURS)) is None  # 우리 이름은 올리기 칸에만 있다
    assert _looks(monkeypatch, before, body("가상일.01", slot=OURS, state="progress"), body("가상일.01", slot=OURS)) is None
    assert _looks(monkeypatch, before, body("가상일.01", state="progress"), body(OURS)).name == OURS


@pytest.mark.parametrize("seen, ok", [
    ((body(OURS),), False),                                       # 숫자까지 앞 결과와 같고 새로 그려진 것을 못 봄
    ((body(OURS, state="progress"), body(OURS)), True),           # 완료 표시가 사라졌다가 다시 나옴
    ((body(OURS) + "검증 진행중", body(OURS)), False),             # 이름만 먼저 바뀌고 숫자는 앞 결과 그대로
    ((body(OURS, bad=1),), True),                                 # 숫자가 달라짐
    ((body(OURS, lines=6),), False),                              # 줄 수가 올린 파일과 다름
])
def test_result_that_cannot_be_told_from_the_previous_one_is_not_accepted(monkeypatch, seen, ok):
    assert (_looks(monkeypatch, body("synthetic.01"), *seen) is not None) is ok


def test_submit_requires_binding_to_a_verified_file_before_any_button_click(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    filing = tmp_path / "synthetic.01"
    filing.write_bytes(b"01G101500")
    clicks = []

    class Page:
        def get_by_text(self, *args, **kwargs):
            return self

        def filter(self, **kwargs):
            return self

        @property
        def last(self):
            return self

        def click(self, **kwargs):
            clicks.append(True)
            raise RuntimeError("UNSAFE_CLICK")

    @contextmanager
    def browser():
        yield Page()

    monkeypatch.setattr(conversion, "hometax_page", browser)
    monkeypatch.setattr(conversion, "_pending_rows", lambda page: [conversion.Pending(
        "가상인", "2026-10", "증여세", "미제출", 100, 10,
    )])
    with pytest.raises(RuntimeError, match="검증"):
        conversion.submit(filing, tmp_path)
    assert not clicks


class BoundPage:
    def __init__(self):
        self.marker = ""
        self.clicked = []

    def evaluate(self, script, value=None):
        if value is not None:
            self.marker = value
        return self.marker

    def get_by_text(self, text, **kwargs):
        self.selected = text
        return self

    def filter(self, **kwargs):
        return self

    @property
    def last(self):
        return self

    def click(self, **kwargs):
        self.clicked.append(self.selected)

    def locator(self, selector):
        return self

    def inner_text(self):
        return "접수 되었습니다. 123-2026-1-1234567890"

    def on(self, event, handler):
        pass

    remove_listener = on


def bind(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    filing = made_filing(tmp_path, "증여세", "가상인", 100, file_name="synthetic.01")
    page = BoundPage()
    row = conversion.Pending("가상인", "2026년1월", "증여세", "미제출", 100, 10, filing_type="정기신고")
    checkpoint.remember({}, checkpoint.digest(filing), row, page)

    @contextmanager
    def browser():
        yield page

    monkeypatch.setattr(conversion, "hometax_page", browser)
    monkeypatch.setattr(conversion, "_pending_rows", lambda page: [row])
    monkeypatch.setattr(conversion, "LIST_STEP", 0)
    monkeypatch.setattr(conversion, "LIST_WAIT", 0.05)
    return filing, page, row


def test_file_edit_or_page_refresh_invalidates_the_prior_validation(tmp_path, monkeypatch):
    filing, page, row = bind(tmp_path, monkeypatch)
    page.marker = ""
    with pytest.raises(RuntimeError, match="화면이 바뀌"):
        conversion.submit(filing, tmp_path)
    assert not page.clicked
    filing.write_bytes(b"edited")
    with pytest.raises(RuntimeError, match="검증 기록"):
        conversion.submit(filing, tmp_path)
    assert not page.clicked


def test_failure_after_submit_click_is_durable_and_blocks_automatic_resubmission(user_says_yes, tmp_path, monkeypatch):
    filing, page, row = bind(tmp_path, monkeypatch)

    def failed_confirmation(*args):
        state = checkpoint.read()
        assert state["history"][checkpoint.digest(filing)]["status"] == "submitting"
        raise RuntimeError("confirmation failed")

    monkeypatch.setattr(conversion, "_confirm", failed_confirmation)
    with pytest.raises(RuntimeError, match="confirmation failed"):
        conversion.submit(filing, tmp_path)
    assert len(page.clicked) == 1
    with pytest.raises(RuntimeError, match="자동 재제출하지 않습니다"):
        conversion.submit(filing, tmp_path)
    assert len(page.clicked) == 1


def test_list_that_changed_while_the_user_window_was_open_is_not_submitted(user_says_yes, tmp_path, monkeypatch):
    """「예」를 누르는 사이 다른 신고가 목록에 늘었다. 단추를 누르지 않고 이력도 남기지 않는다."""
    filing, page, row = bind(tmp_path, monkeypatch)
    monkeypatch.setattr(checkpoint, "locked", _null)  # 잠금(msvcrt)은 다른 시험이 본다. 리눅스 CI에서도 돌게
    rows = [row]
    monkeypatch.setattr(conversion, "_pending_rows", lambda page: [replace(r, listed=len(rows)) for r in rows])
    approved = conversion.submit_guard.user_approved

    @contextmanager
    def slow_user(*args):
        with approved(*args):
            rows.append(replace(row, name="가상타인"))
            yield

    monkeypatch.setattr(conversion.submit_guard, "user_approved", slow_user)
    with pytest.raises(RuntimeError, match="다른 신고가 함께"):
        conversion.submit(filing, tmp_path)
    assert not page.clicked and not checkpoint.read().get("history")


def test_receipt_number_is_recorded_before_saving_pdfs(user_says_yes, tmp_path, monkeypatch):
    filing, page, row = bind(tmp_path, monkeypatch)
    confirmed = []
    monkeypatch.setattr(conversion, "_confirm", lambda page, text: confirmed.append(text))
    monkeypatch.setattr(conversion, "_wait_receipt", lambda *args: None)
    monkeypatch.setattr(conversion, "_settled_rows", lambda page: [row])
    monkeypatch.setattr(conversion, "_wait_until", lambda *args, **kwargs: None)
    monkeypatch.setattr(conversion.popups, "visible_messages", lambda page: [])  # 양도세: 두 번째 확인 없음

    def save(page, number, out, payment, expected=None):
        saved = checkpoint.read()["history"][checkpoint.digest(filing)]
        assert saved == {"status": "submitted", "receipt_no": number}
        raise RuntimeError("PDF failure")

    monkeypatch.setattr(conversion, "_save_receipts", save)
    with pytest.raises(RuntimeError, match="PDF failure"):
        conversion.submit(filing, tmp_path)
    assert confirmed == ["정상 변환된 신고서를 제출합니다"]
    with pytest.raises(RuntimeError, match="자동 재제출하지 않습니다"):
        conversion.submit(filing, tmp_path)


def test_unreadable_receipt_number_stops_with_a_reason_and_blocks_resubmission(user_says_yes, tmp_path, monkeypatch):
    filing, page, row = bind(tmp_path, monkeypatch)
    monkeypatch.setattr(page, "inner_text", lambda: "접수 되었습니다.")  # 접수번호가 보이지 않는 화면
    monkeypatch.setattr(conversion, "_confirm", lambda page, text: None)
    monkeypatch.setattr(conversion, "_wait_receipt", lambda *args: None)
    monkeypatch.setattr(conversion, "_settled_rows", lambda page: [row])
    monkeypatch.setattr(conversion, "_wait_until", lambda *args, **kwargs: None)
    monkeypatch.setattr(conversion.popups, "visible_messages", lambda page: [])
    with pytest.raises(RuntimeError, match="접수번호를 읽지 못했습니다"):
        conversion.submit(filing, tmp_path)
    assert checkpoint.read()["history"][checkpoint.digest(filing)]["status"] == "submitting"
    with pytest.raises(RuntimeError, match="자동 재제출하지 않습니다"):
        conversion.submit(filing, tmp_path)


def test_second_workflow_cannot_acquire_the_same_os_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with checkpoint.locked():
        with pytest.raises(RuntimeError, match="다른 홈택스"):
            with checkpoint.locked():
                pytest.fail("동시에 잠금을 획득하면 안 됨")
    with checkpoint.locked():
        pass


def test_receipt_recovery_uses_the_selected_tax_menu(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    visited = []

    class Page:
        def goto(self, url):
            visited.append(url)

    @contextmanager
    def browser():
        yield Page()

    monkeypatch.setattr(conversion, "hometax_page", browser)
    monkeypatch.setattr(conversion, "login", lambda: "이미 로그인되어 있습니다.")
    monkeypatch.setattr(conversion.login_module, "on_login_page", lambda page: False)
    monkeypatch.setattr(conversion.popups, "handle", lambda page: None)
    monkeypatch.setattr(conversion, "_save_receipts", lambda *args: {"receipt_no": "synthetic"})
    conversion.fetch_receipts("synthetic", tmp_path, "양도소득세")
    assert visited == [conversion.MENU_URL.format(code=conversion.TAXES["양도소득세"][0])]


def test_receipt_download_never_overwrites_an_existing_file(tmp_path, monkeypatch):
    target = tmp_path / "synthetic.pdf"
    second = tmp_path / "synthetic (2).pdf"
    target.write_bytes(b"user-original")
    second.write_bytes(b"older-copy")

    class Button:
        def wait_for(self, **kwargs):
            pass

        def click(self, **kwargs):
            pass

        def nth(self, index):
            return self

        first = property(lambda self: self)

        def get_attribute(self, name):
            return "PDF 저장"

    class Download:
        def save_as(self, path):
            path = Path(path)
            assert not path.exists(), "기존 파일을 덮어쓰면 안 됨"
            path.write_bytes(b"synthetic-download")

        def delete(self):
            pass

    @contextmanager
    def popup(value):
        yield SimpleNamespace(value=value)

    report = SimpleNamespace(
        wait_for_load_state=lambda: None,
        on=lambda *args: None,
        locator=lambda *args: Button(),
        expect_download=lambda **kwargs: popup(Download()),
        close=lambda: None,
    )
    context = SimpleNamespace(pages=[], expect_page=lambda **kwargs: popup(report))
    monkeypatch.setattr(conversion, "_report_ready", lambda report: True)
    monkeypatch.setattr(conversion, "_open_report", lambda page, row, index, *rest: report)
    row = SimpleNamespace(locator=lambda *args: Button())
    saved = conversion._save_report(SimpleNamespace(context=context), row, 0, target)
    assert saved.name == "synthetic (3).pdf"
    assert saved.read_bytes() == b"synthetic-download"
    assert target.read_bytes() == b"user-original" and second.read_bytes() == b"older-copy"


def test_renumbered_upload_name_counts_as_the_same_file_only():
    filing = Path("증여_가상(가상)_20261001_G101500.01")
    assert conversion._shows_file("증여_가상(가상)_20261001_G101500 (3).01", filing)
    assert conversion._shows_file("증여_가상(가상)_20261001_G101500.01", filing)
    assert not conversion._shows_file("증여_다른(가상)_20261001_G101500 (1).01", filing)
    assert not conversion._shows_file("증여_가상(가상)_20261001_G101500 (x).01", filing)


def test_late_rerun_notice_is_confirmed_and_old_result_is_not_taken_as_new(monkeypatch):
    old = body("synthetic.01")
    state = {"notice": True, "confirmed": 0}

    def confirm(page, text):
        if text == conversion.RERUN_NOTICE and state["notice"]:
            state["notice"] = False
            state["confirmed"] += 1
            return True
        return False

    assert _looks(monkeypatch, old, old, body("synthetic.01", clock="29:00"), notice=confirm) is None  # 아직 예전 결과
    assert state["confirmed"] == 1
    state["notice"] = True
    assert _looks(monkeypatch, old, old, body("synthetic.01", state="progress"), body(OURS), notice=confirm).name == OURS


@pytest.mark.parametrize("still_visible,expected", [(True, False), (False, True)])
def test_redrawn_notice_click_fails_fast_and_polling_retries(monkeypatch, still_visible, expected):
    from hometax import popups
    calls = {"n": 0}

    def messages(page):
        calls["n"] += 1
        return [conversion.RERUN_NOTICE] if calls["n"] == 1 or still_visible else []

    class Box:
        def filter(self, **kwargs):
            return self

        def locator(self, selector):
            return self

        last = first = property(lambda self: self)

        def click(self, **kwargs):
            assert kwargs.get("timeout", 30000) <= 5000  # 30초 기본 대기에 걸리지 않는다
            raise TimeoutError("element was detached")

    class Screen:
        def locator(self, selector):
            return Box()

    monkeypatch.setattr(popups, "visible_messages", messages)
    assert conversion._confirm_notice(Screen(), conversion.RERUN_NOTICE) is expected


def test_transfer_payment_list_reports_how_many_slips(monkeypatch):
    # 양도소득세 납부서 「보기」는 새 창 대신 화면 안 「납부서 목록」을 띄운다(2026-10-23 실측).
    clicked = []
    report = object()

    class Element:
        def __init__(self, name, count=1):
            self.name, self._count = name, count

        def nth(self, index):
            return self

        def click(self, **kwargs):
            clicked.append(self.name)

        def count(self):
            return self._count

        @property
        def first(self):
            return self

    class Layer:
        def locator(self, selector):
            return Element("slip-first", 2) if "납부서" in selector else Element("close")

    @contextmanager
    def popup(**kwargs):
        yield SimpleNamespace(value=report)

    page = SimpleNamespace(context=SimpleNamespace(pages=[], expect_page=popup))
    monkeypatch.setattr(conversion, "_payment_list", lambda page: Layer())
    row = SimpleNamespace(locator=lambda selector: Element("view"))
    info = {}
    assert conversion._open_report(page, row, 1, 0, info) is report
    assert clicked == ["view", "slip-first", "close"] and info == {"slips": 2}


def test_gift_payment_list_uses_view_buttons_instead_of_slip_images(monkeypatch):
    # 2026-10-30 증여세 분납 실측: 목록 줄마다 「보기」 버튼이고 납부서 이미지가 없어 0줄로 세고 멈췄다.
    clicked = []
    report = object()

    class Element:
        def __init__(self, name, count):
            self.name, self._count = name, count

        def nth(self, index):
            return self

        def click(self, **kwargs):
            clicked.append(self.name)

        def count(self):
            return self._count

        @property
        def first(self):
            return self

    class Layer:
        def locator(self, selector):
            if "닫기" in selector:
                return Element("close", 1)
            return Element("slip", 2 if "button:has-text('보기')" in selector else 0)

    @contextmanager
    def popup(**kwargs):
        yield SimpleNamespace(value=report)

    page = SimpleNamespace(context=SimpleNamespace(pages=[], expect_page=popup))
    monkeypatch.setattr(conversion, "_payment_list", lambda page: Layer())
    monkeypatch.setattr(conversion.time, "sleep", lambda seconds: None)
    row = SimpleNamespace(locator=lambda selector: Element("view", 1))
    info = {}
    assert conversion._open_report(page, row, 1, 1, info) is report
    assert clicked == ["view", "slip", "close"] and info == {"slips": 2}


def test_payment_list_rows_are_counted_after_they_are_drawn(monkeypatch):
    # 목록 틀이 먼저 뜨고 줄은 나중에 그려진다(2026-10-29 실측: 뜬 직후 0줄, 0.5초 뒤 2줄).
    # 뜬 직후에 세면 분납 2회차 납부서를 놓친다.
    counts = iter([0, 0, 2])

    class Slips:
        def count(self):
            return next(counts, 2)

        def nth(self, index):
            return SimpleNamespace(click=lambda **kwargs: None)

    class Layer:
        def locator(self, selector):
            return Slips() if "납부서" in selector else SimpleNamespace(first=SimpleNamespace(click=lambda **k: None))

    @contextmanager
    def popup(**kwargs):
        yield SimpleNamespace(value=object())

    page = SimpleNamespace(context=SimpleNamespace(pages=[], expect_page=popup))
    monkeypatch.setattr(conversion, "_payment_list", lambda page: Layer())
    monkeypatch.setattr(conversion.time, "sleep", lambda seconds: None)
    row = SimpleNamespace(locator=lambda selector: SimpleNamespace(nth=lambda i: SimpleNamespace(click=lambda: None)))
    info = {}
    conversion._open_report(page, row, 1, 0, info)
    assert info == {"slips": 2}


def test_installment_payment_slips_are_all_saved(tmp_path, monkeypatch):
    # 분납이면 납부서 목록에 두 장이 있다(2026-10-23 사용자 지적). 두 장 모두 받는다.
    calls = []

    def save(page, row, index, target, slip=0, info=None):
        calls.append((index, slip))
        if info is not None:
            info["slips"] = 2 if index == 1 else 1
        target.write_bytes(b"pdf")
        return target

    monkeypatch.setattr(conversion, "_filing_history_row", lambda page, number: object())
    monkeypatch.setattr(conversion, "_save_report", save)
    saved = conversion._save_receipts(object(), "000-0000-0-000000", tmp_path, True)
    assert calls == [(0, 0), (1, 0), (1, 1)]
    assert set(saved) == {"receipt_no", "receipt", "payment", "payment_2"}


def test_missing_installment_slip_is_reported_not_saved_quietly(tmp_path, monkeypatch):
    # 목록이 한 줄로 읽혀도 신고 파일에 분납할 세액이 있으면 두 장이어야 한다(2026-10-29).
    def save(page, row, index, target, slip=0, info=None):
        if info is not None:
            info["slips"] = 1
        target.write_bytes(b"pdf")
        return target

    monkeypatch.setattr(conversion, "_filing_history_row", lambda page, number: object())
    monkeypatch.setattr(conversion, "_save_report", save)
    saved = conversion._save_receipts(object(), "000-0000-0-000000", tmp_path, True, expected=2)
    assert "payment" in saved and "payment_2" not in saved
    assert "2장" in saved["payment_error"] and "1장" in saved["payment_error"]
    assert "payment_error" not in conversion._save_receipts(object(), "000-0000-0-000000", tmp_path, True)


# ---- 기본(사용자 제출): 프로그램은 「전자파일 제출하기」·확인 창을 누르지 않는다(2026-12-11 사용자 결정) ----

def test_user_submit_waits_without_clicking_and_saves_receipts_after_acceptance(tmp_path, monkeypatch):
    filing, page, row = bind(tmp_path, monkeypatch)
    monkeypatch.setattr(checkpoint, "locked", _null)  # 잠금(msvcrt)은 다른 시험이 본다. 리눅스 CI에서도 돌게
    seen = iter([False, False, True])  # 두 번 본 뒤 사용자가 제출해 「접수 되었습니다」가 보인다
    monkeypatch.setattr(conversion, "_visible", lambda page, text: next(seen) if text == "접수 되었습니다" else False)
    monkeypatch.setattr(conversion.time, "sleep", lambda seconds: None)
    saved = {}
    monkeypatch.setattr(conversion, "_save_receipts",
                        lambda page, number, out_dir, payment, expected=None: saved.setdefault("r", {"receipt_no": number}))
    result = conversion.wait_for_user_submit(filing, tmp_path, timeout=60, poll=0)
    assert result == {"receipt_no": "123-2026-1-1234567890"}
    assert "전자파일 제출하기" not in page.clicked  # 사용자가 눌렀다. 프로그램은 접수 창 「닫기」만 누른다
    assert page.clicked == ["닫기"]
    entry = checkpoint.read()["history"][checkpoint.digest(filing)]
    assert entry == {"status": "submitted", "receipt_no": "123-2026-1-1234567890"}


def waiting(tmp_path, monkeypatch, *, messages=(), cert=None, still_on_list=False, goto_fails=False):
    """「제출 대기」 시험 준비: 화면 안 알림·인증서 창·첫 화면으로 옮기기 결과를 가짜로 정한다."""
    filing, page, row = bind(tmp_path, monkeypatch)
    monkeypatch.setattr(checkpoint, "locked", _null)  # 잠금(msvcrt)은 다른 시험이 본다. 리눅스 CI에서도 돌게
    monkeypatch.setattr(conversion.popups, "visible_messages", lambda page: list(messages))
    monkeypatch.setattr(conversion.login_module, "_cert_password", lambda page: cert)
    moved = []

    def goto(url):
        if goto_fails:
            raise RuntimeError("navigation failed")
        moved.append(url)

    page.goto = goto
    # 옮긴 뒤에도 제출 단추가 보이면(still_on_list) 옮기지 못한 것이다
    monkeypatch.setattr(conversion, "_visible",
                        lambda page, text: still_on_list and bool(moved) and text == "전자파일 제출하기")
    return filing, page, row, moved


def test_user_submit_timeout_moves_off_the_submit_screen_before_giving_the_file_back(tmp_path, monkeypatch):
    filing, page, row, moved = waiting(tmp_path, monkeypatch)
    with pytest.raises(TimeoutError, match="다시 진행할 수 있습니다"):
        conversion.wait_for_user_submit(filing, tmp_path, timeout=0, poll=0)
    assert not page.clicked
    assert moved == [conversion.MAIN_URL]  # 제출 단추가 없는 첫 화면으로 옮긴 뒤에만 지웠다
    assert checkpoint.digest(filing) not in checkpoint.read().get("history", {})


@pytest.mark.parametrize("kind", ["confirm", "cert"])
def test_user_submit_never_gives_back_while_a_confirm_or_cert_window_is_open(tmp_path, monkeypatch, kind):
    """사용자가 확인 창·인증서 창을 누르는 중일 수 있다. 모르면 미제출로 적지 않는다."""
    options = {"messages": ["정상 변환된 신고서를 제출합니다"]} if kind == "confirm" else {"cert": object()}
    filing, page, row, moved = waiting(tmp_path, monkeypatch, **options)
    with pytest.raises(checkpoint.NeedsCheck, match="제출 여부를 모릅니다"):
        conversion.wait_for_user_submit(filing, tmp_path, timeout=0, poll=0)
    assert not moved
    assert checkpoint.read()["history"][checkpoint.digest(filing)]["status"] == "submitting"


@pytest.mark.parametrize("failure", ["goto_fails", "still_on_list"])
def test_user_submit_keeps_the_record_when_the_screen_cannot_be_moved(tmp_path, monkeypatch, failure):
    filing, page, row, moved = waiting(tmp_path, monkeypatch, **{failure: True})
    with pytest.raises(checkpoint.NeedsCheck):
        conversion.wait_for_user_submit(filing, tmp_path, timeout=0, poll=0)
    assert checkpoint.read()["history"][checkpoint.digest(filing)]["status"] == "submitting"


def test_user_submit_timeout_after_list_changed_keeps_the_file_blocked(tmp_path, monkeypatch):
    filing, page, row, moved = waiting(tmp_path, monkeypatch)
    rows = iter([[row]] * conversion.LIST_SAME)  # 시작 때는 미제출 한 건, 시간이 다 됐을 때는 목록이 바뀌었다(눌렀을 수 있음)
    monkeypatch.setattr(conversion, "_pending_rows", lambda page: next(rows, []))
    with pytest.raises(checkpoint.NeedsCheck):
        conversion.wait_for_user_submit(filing, tmp_path, timeout=0, poll=0)
    assert not moved
    assert checkpoint.read()["history"][checkpoint.digest(filing)]["status"] == "submitting"
    with pytest.raises(checkpoint.NeedsCheck, match="확인 필요 풀기"):  # 다음 실행은 확인 필요로 알린다
        conversion.wait_for_user_submit(filing, tmp_path, timeout=0, poll=0)


@pytest.mark.parametrize("open_window,released", [(False, True), (True, False)])
def test_cancel_during_wait_takes_the_normal_stop_path(tmp_path, monkeypatch, open_window, released):
    """취소 파일을 만들면(신고 창의 취소) 강제 종료 대신 정상 종료 길로 멈춘다. 안전 조건은 시간 초과와 같다."""
    filing, page, row, moved = waiting(tmp_path, monkeypatch, messages=["확인"] if open_window else ())
    cancel = tmp_path / "cancel"
    cancel.touch()
    monkeypatch.setenv(checkpoint.CANCEL_ENV, str(cancel))
    with pytest.raises(RuntimeError, match="취소했습니다"):
        conversion.wait_for_user_submit(filing, tmp_path, timeout=60, poll=0)
    history = checkpoint.read().get("history", {})
    assert (checkpoint.digest(filing) not in history) is released


def test_release_only_unblocks_a_stuck_submission_never_an_accepted_one(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(checkpoint, "locked", _null)
    monkeypatch.setattr(conversion.runlog, "recording", lambda command: _null())
    filing = tmp_path / "synthetic.01"
    filing.write_bytes(b"01G101500")
    sha = checkpoint.digest(filing)
    checkpoint.mark_submitting({}, sha)
    assert conversion.main(["release", str(filing)]) == 0
    assert sha not in checkpoint.read()["history"]
    checkpoint.mark_submitted(checkpoint.read(), sha, "123-2026-1-1")
    assert conversion.main(["release", str(filing)]) == 1
    assert checkpoint.read()["history"][sha]["status"] == "submitted"  # 이미 접수: 풀지 않는다


def test_run_waits_for_the_user_by_default_and_clicks_only_with_auto_submit(user_says_yes, tmp_path, monkeypatch, capsys):
    filing = tmp_path / "synthetic.01"
    filing.write_bytes(b"01G101500")
    calls = []
    monkeypatch.setattr(conversion, "prepare", lambda tax, path: [])
    monkeypatch.setattr(conversion, "wait_for_user_submit", lambda path, out: calls.append("user") or {})
    monkeypatch.setattr(conversion, "submit", lambda path, out: calls.append("auto") or {})
    monkeypatch.setattr(conversion.runlog, "recording", lambda command: _null())
    assert conversion.main(["run", "증여세", str(filing), str(tmp_path)]) == 0
    assert conversion.main(["run", "증여세", str(filing), str(tmp_path), "--auto-submit"]) == 0
    assert calls == ["user", "auto"]


@contextmanager
def _null():
    yield None


def test_run_result_carries_rename_failure_and_owner_name(user_says_yes, tmp_path, monkeypatch, capsys):
    """이름을 바꾸지 못하면 RESULT에 rename_error를 남긴다. 성명 대조에는 신고 파일의 신고인을 쓴다."""
    import json
    from hometax import receipt_name

    filing = tmp_path / "synthetic.01"
    filing.write_bytes(b"01G101500")
    receipt = tmp_path / "123-2026-1-1.pdf"
    receipt.write_bytes(b"%PDF")
    owners = []
    monkeypatch.setattr(conversion, "prepare", lambda tax, path: [])
    monkeypatch.setattr(conversion, "wait_for_user_submit",
                        lambda path, out: {"receipt_no": "123-2026-1-1", "receipt": str(receipt)})
    monkeypatch.setattr(conversion, "_owner", lambda path: "가상인")

    def fail(pdf, owner="", kind=""):
        owners.append((owner, kind))
        raise receipt_name.RenameUnavailable("파일명변경기가 판별하지 못했습니다")

    monkeypatch.setattr(receipt_name, "rename_receipt", fail)
    monkeypatch.setattr(conversion.runlog, "recording", lambda command: _null())
    assert conversion.main(["run", "증여세", str(filing), str(tmp_path)]) == 0
    result = json.loads(next(line for line in capsys.readouterr().out.splitlines() if line.startswith("RESULT "))[7:])
    assert "판별하지 못했습니다" in result["rename_error"]
    assert result["receipt"] == str(receipt)
    assert owners == [("가상인", "접수증")]
