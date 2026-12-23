"""제출 잠금(안전장치 1)과 첫 실제 제출 전 인증서 확인(안전장치 2). 실제 홈택스·위택스에 접속하지 않는다.

확인 창은 conftest의 `confirm_window` 대역이 받는다(기본 「아니요」). 실제 Windows 창은 띄우지 않는다.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import re
from contextlib import contextmanager
from pathlib import Path

import pytest

import submit_guard
from fake_hometax import filing as made_filing
from submit_guard import __main__ as guard_cli
from submit_guard import certificate
from hometax import checkpoint, conversion, login, popups

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((Path(__file__).parent / "fixtures" / "submit_guard_cases.json").read_text(encoding="utf-8"))


# --- 판정 규칙 ---

@pytest.mark.parametrize("label, box, blocked", CASES["click"])
def test_submit_click_table(label, box, blocked):
    assert submit_guard.is_submit_click(label, box) is blocked


@pytest.mark.parametrize("message, blocked", CASES["dialog"])
def test_submit_dialog_table(message, blocked):
    assert submit_guard.is_submit_dialog(message) is blocked


def test_screen_notices_the_program_answers_by_itself_are_not_submit_kind():
    """프로그램이 스스로 닫는 알림(로그인 뒤 안내·검증 중 알림)은 잠금에 걸리지 않아야 검증이 돈다."""
    for key, _ in popups.RULES:
        assert not submit_guard.is_submit_click("확인", key) and not submit_guard.is_submit_click("취소", key)
    for notice in (conversion.RERUN_NOTICE, conversion.BUSY_NOTICE, conversion.PENDING_BUSY_NOTICE):
        assert not submit_guard.is_submit_click("확인", notice)


# --- 잠금과 사용자 확인 ---

def test_submit_click_is_blocked_without_the_user_and_no_flag_or_env_unlocks_it(monkeypatch):
    monkeypatch.setenv("YANGDOSEOKSA_AUTO_SUBMIT", "1")
    monkeypatch.setenv("JH_SUBMIT_APPROVED", "1")
    with pytest.raises(submit_guard.SubmitBlocked, match="사용자가 Chrome 화면에서 직접"):
        submit_guard.check("전자파일 제출하기")
    with pytest.raises(submit_guard.SubmitBlocked):
        submit_guard.check_dialog("제출하시겠습니까?")
    with pytest.raises(submit_guard.SubmitBlocked):
        submit_guard.check_signature()
    submit_guard.check("제출하러 가기")  # 검증에 필요한 이동 단추는 지나간다
    submit_guard.check_dialog("로그아웃 하시겠습니까?")


def test_user_no_keeps_the_lock_and_the_window_says_it_is_for_the_user_only(confirm_window):
    with pytest.raises(submit_guard.SubmitBlocked, match="「예」를 받지 못해"):
        with submit_guard.user_approved("시험 제출", ["가상 파일"]):
            pytest.fail("「아니요」인데 블록 안으로 들어왔다")
    title, text = confirm_window["asked"][-1]
    assert "사용자 전용" in title and "AI" in title
    assert "가상 파일" in text and "AI·자동 작업은 「예」를 누르지 않고" in text


def test_user_yes_opens_the_lock_only_inside_the_block(user_says_yes):
    with submit_guard.user_approved("시험 제출"):
        submit_guard.check("전자파일 제출하기")
        submit_guard.check_dialog("신고서를 제출하시겠습니까")
        submit_guard.check_signature()
    with pytest.raises(submit_guard.SubmitBlocked):
        submit_guard.check("전자파일 제출하기")


def test_window_that_cannot_be_shown_counts_as_no(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(submit_guard, "ask_user", submit_guard._message_box)
    monkeypatch.setattr(submit_guard, "os", SimpleNamespace(name="posix"))  # 창을 띄울 수 없는 곳
    assert submit_guard.ask("t", ["x"]) is False


def test_cli_answer_is_the_exit_code(confirm_window, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"what": "위택스 제출", "details": ["가상"]})))
    assert guard_cli.main(["ask"]) == 1
    confirm_window["answer"] = True
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"what": "위택스 제출"})))
    assert guard_cli.main(["ask"]) == 0
    assert "위택스 제출" in confirm_window["asked"][-1][1]


# --- 홈택스 경로 ---

class SubmitPage:
    """제출 목록이 떠 있는 가상 홈택스 화면. 어떤 클릭도 기록한다."""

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


def _bound(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    filing = made_filing(tmp_path, "증여세", "가상인", 100, file_name="synthetic.01")
    page = SubmitPage()
    row = conversion.Pending("가상인", "2026년1월", "증여세", "미제출", 100, 10, filing_type="정기신고")
    checkpoint.remember({}, checkpoint.digest(filing), row, page)

    @contextmanager
    def browser():
        yield page
    monkeypatch.setattr(conversion, "hometax_page", browser)
    monkeypatch.setattr(conversion, "_pending_rows", lambda page: [row])
    return filing, page


def test_auto_submit_without_the_user_stops_before_any_click_or_record(tmp_path, monkeypatch, confirm_window):
    filing, page = _bound(tmp_path, monkeypatch)
    with pytest.raises(submit_guard.SubmitBlocked):
        conversion.submit(filing, tmp_path)
    assert page.clicked == []
    assert checkpoint.digest(filing) not in checkpoint.read().get("history", {})  # 「제출 여부 확인 필요」로도 남기지 않는다
    assert "전자파일 제출하기" in confirm_window["asked"][0][1] and "가상인" in confirm_window["asked"][0][1]


def test_submit_confirm_box_is_not_pressed_outside_the_user_block(monkeypatch):
    monkeypatch.setattr(popups, "visible_messages", lambda page: ["정상 변환된 신고서를 제출합니다"])

    class Page:
        def locator(self, selector):
            raise AssertionError("확인 단추를 찾으러 가면 안 된다")
    with pytest.raises(submit_guard.SubmitBlocked):
        conversion._confirm(Page(), "정상 변환된 신고서를 제출합니다", timeout=1)


def test_submit_signature_is_blocked_before_any_password_is_typed(monkeypatch):
    monkeypatch.setattr(login, "_cert_password", lambda page: pytest.fail("비밀번호 칸을 찾으면 안 된다"))
    with pytest.raises(submit_guard.SubmitBlocked, match="제출 전자서명"):
        login._sign(object(), "synthetic-password", purpose="submit")


def test_sign_command_after_login_asks_the_user_and_stops_on_no(monkeypatch, confirm_window):
    monkeypatch.setattr(login.credentials, "load", lambda **kw: ("id", "synthetic-password"))
    monkeypatch.setattr(login, "is_logged_in", lambda page: True)
    monkeypatch.setattr(login, "_sign", lambda *a, **k: pytest.fail("서명하면 안 된다"))

    @contextmanager
    def browser():
        yield object()
    monkeypatch.setattr(login, "hometax_page", browser)
    with pytest.raises(submit_guard.SubmitBlocked):
        login.sign()
    assert "제출 전자서명" in confirm_window["asked"][0][1]


@contextmanager
def _null():
    yield None


def test_run_stops_before_the_submit_stage_when_the_certificate_is_not_confirmed(tmp_path, monkeypatch, capsys):
    filing = tmp_path / "synthetic.01"
    filing.write_bytes(b"01G101500")
    monkeypatch.setattr(conversion, "prepare", lambda tax, path: [])
    monkeypatch.setattr(conversion, "wait_for_user_submit", lambda *a: pytest.fail("제출 대기로 가면 안 된다"))
    monkeypatch.setattr(conversion, "submit", lambda *a: pytest.fail("제출하면 안 된다"))
    monkeypatch.setattr(conversion.runlog, "recording", lambda command: _null())
    assert conversion.main(["run", "증여세", str(filing), str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "SUBMIT_BLOCKED" in out and "인증서" in out


def test_prepare_only_never_asks_about_the_certificate(tmp_path, monkeypatch, confirm_window):
    filing = tmp_path / "synthetic.01"
    filing.write_bytes(b"01G101500")
    monkeypatch.setattr(conversion, "prepare", lambda tax, path: [])
    monkeypatch.setattr(conversion.runlog, "recording", lambda command: _null())
    assert conversion.main(["prepare", "증여세", str(filing)]) == 0
    assert confirm_window["asked"] == []


def test_wetax_run_checks_the_certificate_before_opening_a_browser(tmp_path, monkeypatch, capsys):
    from wetax import conversion as wetax_conversion

    filing = tmp_path / "synthetic.Y13"
    filing.write_bytes(b"synthetic")
    monkeypatch.setattr(wetax_conversion, "configuration", lambda *a, **k: {"state_file": str(tmp_path / "s.json")})
    monkeypatch.setattr(wetax_conversion, "_cert_name_hint", lambda: "")
    monkeypatch.setattr(wetax_conversion.ego, "command", lambda *a: pytest.fail("브라우저를 열면 안 된다"))
    assert wetax_conversion.main(["run", str(filing)]) == 1
    assert "SUBMIT_BLOCKED" in capsys.readouterr().out


def test_no_script_clicks_hidden_from_the_lock():
    """페이지 스크립트로 누르는 길(el.click())은 잠금이 못 본다. 지금 있는 것은 안내 팝업 닫기 둘뿐이다."""
    found = {}
    for path in [*ROOT.glob("hometax/*.py"), *ROOT.glob("wetax/*.py"), *ROOT.glob("wetax/*.mjs")]:
        count = len(re.findall(r"\b(?:el|e|node|elem)\.click\(\)", path.read_text(encoding="utf-8")))
        if count:
            found[path.relative_to(ROOT).as_posix()] = count
    assert found == {"wetax/login.py": 2, "wetax/chrome.mjs": 2}


def test_python_and_node_read_the_same_element_text():
    from submit_guard import playwright_lock

    node = (ROOT / "wetax" / "submit_guard.mjs").read_text(encoding="utf-8")
    for part in ('["dscert", "cxsignIfr"]', "[id$='_wframe'], .w2popup_window, .w2group, [role='dialog'], .ui-dialog, dialog",
                 'e.getAttribute("aria-label")'):
        assert part in playwright_lock.LABEL_JS and part in node


# --- 인증서 확인 ---

def _der(tag: int, body: bytes) -> bytes:
    size = len(body)
    head = bytes([size]) if size < 128 else bytes([0x80 | ((size.bit_length() + 7) // 8)]) + size.to_bytes(
        (size.bit_length() + 7) // 8, "big")
    return bytes([tag]) + head + body


def _name(**attrs: str) -> bytes:
    oids = {"CN": b"\x55\x04\x03", "O": b"\x55\x04\x0a"}
    return _der(0x30, b"".join(_der(0x31, _der(0x30, _der(0x06, oids[k]) + _der(0x0C, v.encode()))) for k, v in attrs.items()))


def make_cert(subject: str, issuer: str, not_after: str, serial: int) -> bytes:
    """가상 X.509 공개 인증서(서명은 의미 없음)."""
    tbs = (_der(0xA0, _der(0x02, b"\x02")) + _der(0x02, serial.to_bytes(4, "big")) + _der(0x30, _der(0x06, b"\x2a\x03"))
           + _name(O=issuer, CN=issuer + "CA")
           + _der(0x30, _der(0x17, b"240101000000Z") + _der(0x18, not_after.encode() + b"Z"))
           + _name(CN=subject))
    return _der(0x30, _der(0x30, tbs) + _der(0x30, _der(0x06, b"\x2a\x03")) + _der(0x03, b"\x00\x01"))


def put_cert(root: Path, folder: str, der: bytes) -> None:
    target = root / "yessign" / "USER" / folder
    target.mkdir(parents=True)
    (target / "signCert.der").write_bytes(der)
    (target / "signPri.key").write_bytes(b"not-a-real-key")  # 개인키는 읽지 않는다


NOW = dt.datetime(2026, 12, 18, 9, 0)


def test_certificate_fields_are_read_from_the_public_file(tmp_path):
    put_cert(tmp_path, "a", make_cert("가상세무사()0001", "yessign", "20271231235959", 0x0ABC))
    [cert] = certificate.find_certificates([tmp_path])
    assert (cert.subject, cert.issuer, cert.not_after.date(), cert.serial) == (
        "가상세무사()0001", "yessign", dt.date(2027, 12, 31), "ABC")


def test_first_real_submit_asks_once_per_certificate(tmp_path, confirm_window):
    put_cert(tmp_path, "a", make_cert("가상세무사", "yessign", "20271231235959", 1))
    store = tmp_path / "confirmed.json"
    with pytest.raises(certificate.CertificateNotConfirmed):
        certificate.confirm_before_submit("홈택스", roots=[tmp_path], store=store, now=NOW)
    title, text = confirm_window["asked"][-1]
    assert "사용자 전용" in title and "가상세무사" in text and "2027-12-31" in text
    assert not store.exists()
    confirm_window["answer"] = True
    certificate.confirm_before_submit("홈택스", roots=[tmp_path], store=store, now=NOW)
    asked = len(confirm_window["asked"])
    certificate.confirm_before_submit("위택스", roots=[tmp_path], store=store, now=NOW)
    assert len(confirm_window["asked"]) == asked  # 같은 인증서는 다시 묻지 않는다
    put_cert(tmp_path, "b", make_cert("새인증서", "yessign", "20281231235959", 2))
    confirm_window["answer"] = False
    with pytest.raises(certificate.CertificateNotConfirmed):  # 인증서가 바뀌면 다시 묻는다
        certificate.confirm_before_submit("홈택스", roots=[tmp_path], store=store, now=NOW)
    assert "2개" in confirm_window["asked"][-1][1]


def test_name_hint_picks_one_certificate(tmp_path, confirm_window):
    put_cert(tmp_path, "a", make_cert("가상세무사", "yessign", "20271231235959", 1))
    put_cert(tmp_path, "b", make_cert("다른사람", "yessign", "20271231235959", 2))
    confirm_window["answer"] = True
    certificate.confirm_before_submit("위택스", "가상세무사", roots=[tmp_path], store=tmp_path / "c.json", now=NOW)
    text = confirm_window["asked"][-1][1]
    assert "가상세무사" in text and "다른사람" not in text


def test_expired_certificate_stops_without_asking(tmp_path, confirm_window):
    put_cert(tmp_path, "a", make_cert("가상세무사", "yessign", "20261201000000", 1))
    with pytest.raises(certificate.CertificateNotConfirmed, match="만료"):
        certificate.confirm_before_submit("홈택스", roots=[tmp_path], store=tmp_path / "c.json", now=NOW)
    assert confirm_window["asked"] == []


def test_certificate_close_to_expiry_is_flagged(tmp_path, confirm_window):
    put_cert(tmp_path, "a", make_cert("가상세무사", "yessign", "20270105000000", 1))
    with pytest.raises(certificate.CertificateNotConfirmed):
        certificate.confirm_before_submit("홈택스", roots=[tmp_path], store=tmp_path / "c.json", now=NOW)
    assert "갱신 필요" in confirm_window["asked"][-1][1]


def test_no_certificate_file_asks_every_time_and_records_nothing(tmp_path, confirm_window):
    store = tmp_path / "c.json"
    confirm_window["answer"] = True
    certificate.confirm_before_submit("홈택스", roots=[tmp_path / "none"], store=store, now=NOW)
    certificate.confirm_before_submit("홈택스", roots=[tmp_path / "none"], store=store, now=NOW)
    assert len(confirm_window["asked"]) == 2 and not store.exists()
    assert "찾지 못했습니다" in confirm_window["asked"][0][1]


def test_broken_certificate_file_is_skipped(tmp_path):
    put_cert(tmp_path, "a", b"\x30\x82\xff\xff broken")
    assert certificate.find_certificates([tmp_path]) == []


import builtins  # noqa: E402


# --- 누를 요소가 없을 때(2026-12-19): 제출 잠금이 아니라 「찾지 못함」으로 알린다 ---

class TimeoutError(Exception):  # Playwright의 TimeoutError처럼 이름만 같은 예외
    pass


class FakeLocator:
    def __init__(self, error=None, count=0, label=("", "")):
        self.error, self.n, self.label, self.timeouts = error, count, label, []

    def filter(self, **kwargs):
        return self

    def count(self):
        if isinstance(self.n, Exception):
            raise self.n
        return self.n

    def evaluate(self, js, timeout=None):
        self.timeouts.append(timeout)
        if self.error:
            raise self.error
        return list(self.label)


def test_missing_element_is_reported_as_not_found_not_as_a_submit_lock():
    from submit_guard import playwright_lock
    target = FakeLocator(TimeoutError("Timeout 10000ms exceeded"), count=0)
    with pytest.raises(playwright_lock.TargetNotFound, match="찾지 못했습니다") as found:
        playwright_lock.guard(target, 10000)
    assert not isinstance(found.value, submit_guard.SubmitBlocked)
    assert isinstance(found.value, builtins.TimeoutError)  # 기존 `except TimeoutError` 처리에도 걸린다
    assert target.timeouts == [10000]  # 누르는 호출에 준 시간만 기다린다


@pytest.mark.parametrize("target", [
    FakeLocator(TimeoutError("timeout"), count=1),          # 요소는 있는데 못 읽음
    FakeLocator(TimeoutError("timeout"), count=RuntimeError("x")),  # 세지 못함
    FakeLocator(RuntimeError("strict mode violation"), count=0),   # 시간 초과가 아닌 오류
])
def test_unreadable_but_present_or_uncertain_element_is_still_blocked(target):
    from submit_guard import playwright_lock
    with pytest.raises(submit_guard.SubmitBlocked, match="읽지 못해"):
        playwright_lock.guard(target)


def test_submit_button_that_is_found_is_still_blocked():
    from submit_guard import playwright_lock
    with pytest.raises(submit_guard.SubmitBlocked):
        playwright_lock.guard(FakeLocator(label=("전자파일 제출하기", "")), 5000)
    playwright_lock.guard(FakeLocator(label=("다음", "")), 5000)  # 제출 계열이 아니면 그대로 누른다
