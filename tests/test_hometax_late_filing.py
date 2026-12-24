"""기한후신고 파일(이름 끝 .03이거나 내용의 상세코드가 03)은 올리기 전에 까닭을 알리고 멈춘다(2026-12-24). 가상 자료만 쓴다.

국세청 파일설명서: 이름은 날짜 8자리+서식코드 7자리.신고구분상세코드 2자리다. 양도소득세 V5.17(26쪽)은 01 정기신고와 03 기한후신고를
받고, 상속세(2026년 2월)·증여세(2025년 10월 v2.0)는 「6. 파일명 부여 방법」 표에서 01만 해당(O)하고 02·03·04는 해당하지 않는다(×).
"""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

import fake_hometax
from hometax import batch, conversion

REASONS = {"양도소득세": "메뉴", "증여세": "v2.0) 「6. 파일명 부여 방법」", "상속세": "2026년 2월) 「6. 파일명 부여 방법」"}


def late(folder, tax, suffix=".03"):
    path = fake_hometax.filing(folder, tax, detail="03")
    return path.rename(path.with_suffix(suffix))


@pytest.mark.parametrize("suffix", [".03", ".01"])
@pytest.mark.parametrize("tax", list(REASONS))
def test_late_filing_file_stops_with_a_reason_before_opening_hometax(tmp_path, monkeypatch, tax, suffix):
    """이름만 .01로 바꾼 파일도 같은 안내로 멈춘다."""
    filing = late(tmp_path, tax, suffix)
    monkeypatch.setattr(conversion, "hometax_page", lambda: pytest.fail("홈택스를 열면 안 됨"))
    for check in (lambda: conversion.check_file(tax, filing), lambda: conversion.validate(tax, filing)):
        with pytest.raises(RuntimeError, match="기한후신고") as stop:
            check()
        assert REASONS[tax] in str(stop.value) and "Y13" not in str(stop.value)
    with pytest.raises(ValueError, match="기한후신고") as stop:  # 일괄 신고와 끌어다 놓기
        batch.plan([filing])
    assert REASONS[tax] in str(stop.value) and ".01로 바꿔" in str(stop.value)


@pytest.mark.parametrize("detail", ["01", "02"])
@pytest.mark.parametrize("tax", list(REASONS))
def test_other_filings_named_01_are_not_called_late(tmp_path, tax, detail):
    """다른 자리에 03(예정신고 구분코드 등)이 있어도 기한후신고로 보지 않는다."""
    filing = fake_hometax.filing(tmp_path, tax, detail=detail, kind="03", period="202603")
    assert batch.late_filing_reason(filing) == ""
    conversion.check_file(tax, filing)
    assert batch.classify(filing).tax == tax


def test_other_extensions_keep_the_general_message(tmp_path):
    other = tmp_path / "가상.03"
    other.write_bytes(b"01Z999900" + b" " * 20)
    with pytest.raises(ValueError, match="신고 파일이 아닙니다"):
        batch.classify(other)
    with pytest.raises(RuntimeError, match=r"\(\.01\)을 선택하세요"):
        conversion.check_file("양도소득세", other)


@pytest.mark.parametrize("suffix", [".03", ".01"])
def test_the_hometax_window_explains_before_starting(tmp_path, monkeypatch, suffix):
    from submit_ui.hometax import HometaxDialog

    app = QApplication.instance() or QApplication([])
    dialog = HometaxDialog("양도소득세")
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[2]))
    monkeypatch.setattr(dialog, "run", lambda *args: pytest.fail("신고를 시작하면 안 됨"))
    dialog.path.setText(str(late(tmp_path, "양도소득세", suffix)))
    dialog.start()
    assert len(shown) == 1 and "기한후신고" in shown[0]
    dialog.deleteLater()
    app.processEvents()
