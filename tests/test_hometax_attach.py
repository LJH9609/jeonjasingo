"""부속서류 제출: 신고 파일에서 납세자 번호 읽기, 접수번호 찾기, 첨부 파일 검사, 재제출 막기(가상 자료)."""
from contextlib import nullcontext

import pytest

from hometax import attach, checkpoint

FAKE_ID = b"9001011234567"  # 가상 번호


def filing(tmp_path, record=b"01C116300" + FAKE_ID + b"   rest"):
    path = tmp_path / "transfer.01"
    path.write_bytes(record + b"\r\n02C116300 next\r\n")
    return path


def test_taxpayer_id_is_read_from_the_01_record(tmp_path):
    assert attach.taxpayer_id(filing(tmp_path)) == FAKE_ID.decode()


@pytest.mark.parametrize("record", [b"01C116300", b"01C116300ABCDEF1234567", b"02C116300" + FAKE_ID])
def test_unreadable_taxpayer_id_stops(tmp_path, record):
    with pytest.raises(ValueError):
        attach.taxpayer_id(filing(tmp_path, record))


def test_taxpayer_name_reads_transfer_01_and_gift_02_records(tmp_path):
    transfer = tmp_path / "transfer.01"
    transfer.write_bytes(b"01C116300" + FAKE_ID + b" " * 49 + "가상일".encode("cp949").ljust(30) + b"\r\n")
    gift = tmp_path / "gift.01"  # 01은 세무대리인 성명(59~64바이트), 수증자 성명은 02 레코드 23~52바이트
    gift.write_bytes(b"01G101500" + FAKE_ID + b" " * 36 + "대리인".encode("cp949").ljust(30) + b"\r\n"
                     + b"02G101500" + FAKE_ID + "가상이".encode("cp949").ljust(30) + b"1165010100\r\n")
    assert attach.taxpayer_name(transfer) == "가상일"
    assert attach.taxpayer_name(gift) == "가상이"


def test_taxpayer_name_stops_for_unsupported_forms(tmp_path):
    estate = tmp_path / "estate.01"
    estate.write_bytes(b"01G101000" + FAKE_ID + b"\r\n")
    with pytest.raises(ValueError, match="양도소득세·증여세"):
        attach.taxpayer_name(estate)


def test_receipt_number_comes_from_the_submission_history(tmp_path, monkeypatch):
    path = filing(tmp_path)
    history = {checkpoint.digest(path): {"status": "submitted", "receipt_no": "000-0000-0-000000000001"}}
    monkeypatch.setattr(checkpoint, "read", lambda: {"history": history})
    assert attach.receipt_for(path) == "000-0000-0-000000000001"
    monkeypatch.setattr(checkpoint, "read", lambda: {"history": {}})
    with pytest.raises(RuntimeError, match="--receipt"):
        attach.receipt_for(path)


def test_attachments_must_be_distinct_pdfs_within_the_limit(tmp_path, monkeypatch):
    first, second = tmp_path / "a.pdf", tmp_path / "b.pdf"
    first.write_bytes(b"%PDF a")
    second.write_bytes(b"%PDF b")
    attach.check_files([first, second])
    image = tmp_path / "c.png"
    image.write_bytes(b"png")
    with pytest.raises(ValueError, match="PDF"):
        attach.check_files([image])
    with pytest.raises(ValueError):
        attach.check_files([])
    monkeypatch.setattr(attach, "LIMIT", 5)
    with pytest.raises(ValueError, match="50MB"):
        attach.check_files([first, second])


def test_row_state_binds_receipt_and_taxpayer():
    row = "2026년1월 양도소득세 예정신고서 가상 900101******* 000-0000-0-000000000001 보기 첨부하기"
    assert attach.row_state(row, "000-0000-0-000000000001", "900101") == "open"
    assert attach.row_state(row.replace("첨부하기", "제출내역보기"), "000-0000-0-000000000001", "900101") == "done"
    with pytest.raises(RuntimeError, match="맞지 않습니다"):
        attach.row_state(row, "000-0000-0-000000000001", "800101")
    with pytest.raises(RuntimeError, match="맞지 않습니다"):
        attach.row_state(row, "000-0000-0-000000000009", "900101")


def test_already_attached_receipt_is_not_submitted_again(tmp_path, monkeypatch):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF")
    monkeypatch.setattr(checkpoint, "locked", nullcontext)
    monkeypatch.setattr(checkpoint, "read", lambda: {"attachments": {"R-1": {"status": "submitting"}}})
    monkeypatch.setattr(attach.c, "login", lambda: pytest.fail("로그인 전에 멈춰야 한다"))
    with pytest.raises(RuntimeError, match="불명확"):
        attach.attach("양도소득세", filing(tmp_path), [pdf], receipt_no="R-1")


def test_usage_is_shown_without_enough_arguments(capsys):
    assert attach.main(["양도소득세"]) == 2
    assert "부속" in capsys.readouterr().out


def test_row_text_hides_whole_and_masked_resident_numbers():
    # 2026-10-30: 화면이 가린 「앞 6자리-*******」도 실행 기록에 앞자리가 남았다.
    text = "증여세 가상이 900101******* 접수 900101-1234567 900101-******* 114-2026-2-000000000001 첨부하기"
    shown = attach.masked(text)
    assert "900101" not in shown and "114-2026-2-000000000001" in shown and "첨부하기" in shown
