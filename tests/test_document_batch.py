"""실제 사이트 없이 선택 목록과 별도로 준비한 가상 PDF를 대조한다."""

from dataclasses import replace
from datetime import date, timedelta
from hashlib import sha256

import pymupdf
import pytest

from hometax.document_batch import Filing, Document, collect

DAY = date(2026, 1, 1)
A = Filing("client-a", "r1", DAY)
B = Filing("client-b", "r2", DAY + timedelta(days=1))
REPORT = Document(A, "report")
RECEIPT = Document(A, "receipt")
SLIP = Document(B, "payment")
SECOND = Document(B, "payment", 2)


def pdf(text):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((40, 50), text)
        return doc.tobytes()


@pytest.fixture
def files():
    return {key: pdf(str(i)) for i, key in enumerate((REPORT, RECEIPT, SLIP, SECOND))}


def run(folder, files, read, selected=(REPORT, RECEIPT, SLIP, SECOND)):
    inventory = {key: sha256(data).hexdigest() for key, data in files.items()}
    return collect(selected, DAY, B.filed, inventory, read, folder)


def test_only_selected_and_both_dates(tmp_path, files):
    calls = []

    def read(key):
        calls.append(key)
        return files[key]

    selected = (REPORT, SLIP, SECOND)
    results = run(tmp_path, files, read, selected)
    assert calls == list(selected)
    assert [r.status for r in results] == ["saved"] * 3
    assert {p.read_bytes() for p in tmp_path.iterdir()} == {files[k] for k in selected}
    assert [r.path.stem.split("_")[-1] for r in results] == ["신고서", "납부서", "2"]


@pytest.mark.parametrize(
    "selection",
    [
        (),
        (REPORT, REPORT),
        (REPORT, replace(REPORT, kind="other")),
        (replace(RECEIPT, part=2),),
        (replace(SLIP, part=0),),
        (REPORT, replace(RECEIPT, filing=replace(A, client=B.client))),
        (REPORT, replace(SLIP, filing=replace(B, filed=DAY - timedelta(days=1)))),
        (REPORT, replace(SLIP, filing=replace(B, filed=B.filed + timedelta(days=1)))),
    ],
)
def test_invalid_plan_stops_before_read(tmp_path, files, selection):
    with pytest.raises(ValueError):
        run(tmp_path, files, lambda _: pytest.fail(), selection)
    assert not list(tmp_path.iterdir())


def test_missing_and_wrong_bytes_are_never_success(tmp_path, files):
    del files[SECOND]
    results = run(tmp_path, files, lambda key: files[SLIP] if key == REPORT else files[key])
    assert [r.status for r in results] == ["mismatch", "saved", "saved", "missing"]
    assert len(list(tmp_path.iterdir())) == 2


def test_resume_after_error_and_conflict(tmp_path, files):
    def read(key):
        if key == RECEIPT:
            raise OSError("private")
        return files[key]

    first = run(tmp_path, files, read)
    assert [r.status for r in first] == ["saved", "error", "saved", "saved"]
    assert "private" not in repr(first)
    first[0].path.write_bytes(b"existing")
    first[2].path.unlink()
    calls = []

    def retry(key):
        calls.append(key)
        return files[key]

    second = run(tmp_path, files, retry)
    assert calls == [RECEIPT, SLIP]
    assert [r.status for r in second] == ["conflict", "saved", "saved", "verified"]
    assert first[0].path.read_bytes() == b"existing"
    assert len(list(tmp_path.iterdir())) == 4


def test_repeated_content_and_broken_pdf(tmp_path, files):
    files[SECOND] = files[SLIP]
    with pytest.raises(ValueError):
        run(tmp_path, files, lambda _: pytest.fail())
    files[SECOND] = b"%PDF-broken"
    assert run(tmp_path, files, files.get, (SECOND,))[0].status == "invalid"
    assert not list(tmp_path.iterdir())


def test_concurrent_file_creation_never_replaces_it(tmp_path, files, monkeypatch):
    from hometax import document_batch

    link = document_batch.os.link

    def race(source, target):
        target.write_bytes(b"other")
        link(source, target)

    monkeypatch.setattr(document_batch.os, "link", race)
    (result,) = run(tmp_path, files, files.get, (RECEIPT,))
    assert result.status == "conflict"
    assert result.path.read_bytes() == b"other"
    assert list(tmp_path.iterdir()) == [result.path]


def test_changed_plan_cannot_redirect_later_documents(tmp_path, files):
    inventory = {k: sha256(v).hexdigest() for k, v in files.items()}

    def read(key):
        inventory[RECEIPT] = inventory[SLIP]
        return files[SLIP] if key == RECEIPT else files[key]

    results = collect([REPORT, RECEIPT], DAY, DAY, inventory, read, tmp_path)
    assert [r.status for r in results] == ["saved", "mismatch"]


def test_period_and_identity_required(tmp_path, files):
    for start, end in ((None, DAY), (DAY, None), (B.filed, DAY)):
        with pytest.raises(ValueError):
            collect([REPORT], start, end, {}, lambda _: pytest.fail(), tmp_path)
    for filing in (replace(A, client=" "), replace(A, receipt="")):
        with pytest.raises(ValueError):
            run(tmp_path, files, lambda _: pytest.fail(), (replace(REPORT, filing=filing),))
    assert not list(tmp_path.iterdir())
