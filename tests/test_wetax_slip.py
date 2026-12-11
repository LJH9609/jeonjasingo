import json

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


def test_missing_wetax_tab_gives_a_reason(tmp_path, monkeypatch):
    # 실제 Chrome에 붙지 않는다. 위택스 탭이 없는 가상 브라우저로 사유가 있는 오류를 확인한다.
    # playwright가 없는 화면용 .venv에서도 돌도록 모듈째 가짜로 넣는다.
    import sys
    from contextlib import contextmanager
    from types import SimpleNamespace

    class Browser:
        contexts = [SimpleNamespace(pages=[SimpleNamespace(url="about:blank")])]

    @contextmanager
    def fake_playwright():
        yield SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda url, timeout=None: Browser()))

    monkeypatch.setattr(slip, "check_file", lambda filing: SimpleNamespace(sha256="hash"))
    monkeypatch.setattr(slip, "submitted_row", lambda sha256: {})
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(sync_playwright=fake_playwright))
    with pytest.raises(RuntimeError, match="위택스 탭"):
        slip.fetch(tmp_path / "local.Y13", tmp_path)
    Browser.contexts = []  # 열린 창이 하나도 없을 때도 같은 사유
    with pytest.raises(RuntimeError, match="위택스 탭"):
        slip.fetch(tmp_path / "local.Y13", tmp_path)
