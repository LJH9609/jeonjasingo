"""가상 전용 표식이 있는 PDF만 만든다. 선택 목록과 본문은 서로 독립적이다."""
from datetime import date
import errno

import pymupdf
import pytest

from hometax.document_batch import Document, Filing, collect_samples

DAY = date(2026, 1, 1)
FILING = Filing("가상일", "R-101", DAY)
REPORT = Document(FILING, "report")
RECEIPT = Document(FILING, "receipt")
FIRST = Document(FILING, "payment")
SECOND = Document(FILING, "payment", 2)
DATES = {FILING: (date(2026, 2, 1), date(2026, 3, 1))}
HEADER = ["SAMPLE-V1", "R-101", "2026-01-01"]
FORM = ["양도소득과세표준 신고 및 납부계산서", "성명 가상일 주민등록번호"]
ACK = ["접수증", "성명 가상일"]
SLIP = ["납부서", "성명 가상일", "2026-02-01"]


def pdf(*pages):
    with pymupdf.open() as doc:
        for rows in pages:
            page = doc.new_page()
            for i, row in enumerate(rows):
                page.insert_text((40, 50 + i * 23), row, fontname="korea" if not row.isascii() else "helv")
        return doc.tobytes()


def run(folder, selected, read):
    return collect_samples(selected, DAY, DAY, DATES, read, folder)


def test_read_body_and_retry_only_missing_installment(tmp_path):
    files = {REPORT: pdf(HEADER + FORM), RECEIPT: pdf(HEADER + ACK), FIRST: pdf(HEADER + SLIP)}
    selection = [REPORT, RECEIPT, FIRST, SECOND]
    results = run(tmp_path, selection, files.get)
    assert [r.status for r in results] == ["saved", "saved", "saved", "missing"]
    assert {p.read_bytes() for p in tmp_path.iterdir()} == set(files.values())
    calls = []

    def retry(key):
        calls.append(key)
        return pdf(HEADER + ["납부서", "성명 가상일", "2026-03-01"])

    assert [r.status for r in run(tmp_path, selection, retry)] == ["verified"] * 3 + ["saved"]
    assert calls == [SECOND]


@pytest.mark.parametrize("rows", [
    HEADER + ["접수증", "성명 가상이"],
    HEADER + ["납부서", "성명 가상일", "2026-02-01"],
    HEADER + FORM,
    ["SAMPLE-V1", "R-1010", "2026-01-01"] + ACK,
    ["SAMPLE-V1", "R-101", "2026-01-02"] + ACK,
    HEADER + ACK + ["성명 가상이"],
    HEADER + ["접수증", "성명 가상*"],
    HEADER + ["접수증"],
    HEADER[1:] + ACK,
    [],
])
def test_matching_filename_does_not_prove_content(tmp_path, rows):
    path = run(tmp_path, [RECEIPT], lambda _: None)[0].path
    path.write_bytes(pdf(rows))
    original = path.read_bytes()
    assert run(tmp_path, [RECEIPT], lambda _: pytest.fail())[0].status == "conflict"
    assert path.read_bytes() == original
    path.unlink()
    assert run(tmp_path, [RECEIPT], lambda _: original)[0].status in {"mismatch", "unreadable"}
    assert not list(tmp_path.iterdir())


def test_mixed_pages_and_wrong_report_owner(tmp_path):
    for data in (pdf(HEADER + ACK, HEADER + FORM), pdf(HEADER + [FORM[0], "성명 가상이 주민등록번호"])):
        assert run(tmp_path, [REPORT], lambda _: data)[0].status in {"mismatch", "unreadable"}
    assert not list(tmp_path.iterdir())


def test_due_dates_must_identify_every_selected_installment(tmp_path):
    with pytest.raises(ValueError):
        run(tmp_path, [FIRST], lambda _: pytest.fail())
    for dates in ({}, {FILING: (DAY, DAY)}):
        with pytest.raises(ValueError):
            collect_samples([FIRST, SECOND], DAY, DAY, dates, lambda _: pytest.fail(), tmp_path)
    results = run(tmp_path, [FIRST, SECOND], lambda _: pdf(HEADER + SLIP))
    assert [r.status for r in results] == ["saved", "mismatch"]
    assert len(list(tmp_path.iterdir())) == 1


def test_no_hard_links_keeps_existing_files_and_cleans_temp(tmp_path, monkeypatch):
    existing = run(tmp_path, [REPORT], lambda _: None)[0].path
    existing.write_bytes(b"original")

    def unsupported(*args):
        raise OSError(errno.ENOTSUP, "private")

    monkeypatch.setattr("hometax.document_batch.os.link", unsupported)
    results = run(tmp_path, [REPORT, RECEIPT], lambda _: pdf(HEADER + ACK))
    assert [r.status for r in results] == ["conflict", "link_unsupported"]
    assert "하드 링크" in results[1].message
    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == b"original"


def test_same_name_different_receipt_and_wrong_client_are_not_interchangeable(tmp_path):
    other = Document(Filing("가상일", "R-102", DAY), "receipt")
    third = Document(Filing("가상이", "R-103", DAY), "receipt")
    docs = {
        RECEIPT: pdf(HEADER + ACK),
        other: pdf(HEADER + ACK),
        third: pdf(["SAMPLE-V1", "R-103", "2026-01-01", "접수증", "성명 가상일"]),
    }
    results = run(tmp_path, [RECEIPT, other, third], docs.get)
    assert [r.status for r in results] == ["saved", "mismatch", "mismatch"]
    assert list(tmp_path.iterdir()) == [results[0].path]


def test_report_mixed_title_and_masked_selection(tmp_path):
    data = pdf(HEADER + [FORM[0] + " 접수증", FORM[1]])
    assert run(tmp_path, [REPORT], lambda _: data)[0].status == "unreadable"
    with pytest.raises(ValueError):
        run(tmp_path, [Document(Filing("가상*", "R-101", DAY), "receipt")], lambda _: pytest.fail())
    assert not list(tmp_path.iterdir())
