import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from wetax import slip


def pdf_with(text: str) -> bytes:
    from io import BytesIO

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas
    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    out = BytesIO()
    page = canvas.Canvas(out)
    page.setFont("HYSMyeongJo-Medium", 9)
    for index, line in enumerate(text.splitlines()):
        page.drawString(30, 800 - index * 12, line)
    page.save()
    return out.getvalue()


def test_slip_without_account_numbers_is_not_ready():
    pytest.importorskip("reportlab")
    filled = "아래 가상계좌로 계좌이체하여 납부하실 수 있습니다.\n기업은행 000000-00-000000\n국민은행 000000-00-000000"
    empty = "아래 가상계좌로 계좌이체하여 납부하실 수 있습니다.\n기업은행\n국민은행"
    assert slip.has_virtual_account(pdf_with(filled))
    assert not slip.has_virtual_account(pdf_with(empty))


def write_state(tmp_path, monkeypatch, entry):
    monkeypatch.setattr(slip, "work_dir", lambda: tmp_path)
    (tmp_path / "chrome-session.json").write_text(json.dumps({"history": {"hash": entry}}), encoding="utf-8")


def test_only_confirmed_single_submission_is_fetched(tmp_path, monkeypatch):
    row = {"jurisdiction": "가상시", "name": "가상인", "year": "2026", "due_date": "2027-03-02", "payable": 1000}
    for entry in ({"status": "submission_unknown", "at": "2026-10-23T00:00:00Z", "rows": [row]},
                  {"status": "submitted", "at": "2026-10-23T00:00:00Z"},
                  {"status": "submitted", "at": "2026-10-23T00:00:00Z", "rows": [row, row]}):
        write_state(tmp_path, monkeypatch, entry)
        with pytest.raises(RuntimeError):
            slip.submitted_row("hash")


def test_filing_date_is_korean_date(tmp_path, monkeypatch):
    # UTC 10월 22일 23시는 한국 10월 23일 08시다. 신고내역의 신고일자와 맞춘다.
    row = {"jurisdiction": "가상시", "name": "가상인", "year": "2026", "due_date": "2027-03-02", "payable": 1000}
    write_state(tmp_path, monkeypatch, {"status": "submitted", "at": "2026-10-22T23:00:00.000Z", "rows": [row]})
    assert slip.submitted_row("hash")["filed_on"] == "2026-10-23"


def test_fetch_uses_persistent_context_and_logs_in_when_logged_out(tmp_path, monkeypatch):
    events = []

    class FakePage:
        def goto(self, url):
            events.append(("goto", url))

        def wait_for_load_state(self):
            events.append(("load",))

    @contextmanager
    def fake_wetax_page():
        events.append(("open_persistent",))
        yield FakePage()
        events.append(("close_persistent",))

    monkeypatch.setattr(slip, "check_file", lambda filing: SimpleNamespace(sha256="abcdef1234567890"))
    monkeypatch.setattr(slip, "submitted_row", lambda sha256: {"name": "가상인"})
    monkeypatch.setattr(slip.wetax_browser, "wetax_page", fake_wetax_page)
    monkeypatch.setattr(slip.wetax_login, "is_logged_in", lambda page: False)
    monkeypatch.setattr(slip.wetax_login, "load", lambda: "secret-handle")
    monkeypatch.setattr(slip.wetax_login, "login_page", lambda page, secret: events.append(("login", secret)))
    monkeypatch.setattr(slip, "_history_row", lambda page, row: "row")
    monkeypatch.setattr(slip, "_report_id", lambda page, listed: "999")
    monkeypatch.setattr(slip, "_slip_pdf", lambda page, report_id: b"%PDF-synthetic")
    monkeypatch.setattr(slip, "has_virtual_account", lambda pdf: True)

    saved = slip.fetch(tmp_path / "local.Y13", tmp_path)
    assert saved.read_bytes() == b"%PDF-synthetic"
    assert ("open_persistent",) in events
    assert ("login", "secret-handle") in events
    assert ("close_persistent",) in events
