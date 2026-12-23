"""받은 접수증·납부서의 위치 기록(received_files.json). 양도석사가 읽으므로 모양을 손으로 적어 견준다. 가상 자료만 쓴다."""
from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pytest

from hometax import checkpoint, conversion, receipt_name, received

NUMBER = "123-2026-1-1234567890"
OTHER_NUMBER = "123-2026-1-9999999999"
SHA = "a" * 64
OTHER_SHA = "b" * 64


@contextmanager
def _null(*args):
    yield None


REAL_LOCK = received._locked


@pytest.fixture(autouse=True)
def no_os_lock(monkeypatch):
    """잠금(msvcrt)은 Windows 전용이라 잠금 시험에서만 진짜를 쓴다. 나머지는 리눅스 CI에서도 돈다."""
    monkeypatch.setattr(received, "_locked", _null)


def history(**entries) -> None:
    checkpoint.write({"history": entries})


def submitted(number: str) -> dict:
    return {"status": "submitted", "receipt_no": number}


def pdf(folder: Path, name: str) -> str:
    path = folder / name
    path.write_bytes(b"%PDF")
    return str(path)


def store() -> Path:
    return checkpoint.root() / "received_files.json"


def entries() -> list[tuple[str, str, str]]:
    return [(e["sha256"], e["kind"], e["path"]) for e in json.loads(store().read_text(encoding="utf-8"))["files"]]


def test_record_has_the_agreed_shape(tmp_path):
    history(**{SHA: submitted(NUMBER)})
    receipt, slip = pdf(tmp_path, "가상님 접수증.pdf"), pdf(tmp_path, "가상님 납부서.pdf")
    received.record({"receipt_no": NUMBER, "receipt": receipt, "payment": slip})
    data = json.loads(store().read_text(encoding="utf-8"))
    assert set(data) == {"version", "files"} and data["version"] == 1
    assert [set(entry) for entry in data["files"]] == [{"sha256", "kind", "path", "received_at"}] * 2
    assert entries() == [(SHA, "접수증", receipt), (SHA, "납부서", slip)]
    assert all(datetime.fromisoformat(entry["received_at"]).tzinfo for entry in data["files"])


def test_relative_path_is_recorded_as_absolute(tmp_path, monkeypatch):
    history(**{SHA: submitted(NUMBER)})
    pdf(tmp_path, "접수증.pdf")
    monkeypatch.chdir(tmp_path)
    received.record({"receipt_no": NUMBER, "receipt": "접수증.pdf"})
    assert entries() == [(SHA, "접수증", str(tmp_path / "접수증.pdf"))]


def test_receiving_again_replaces_only_the_same_filing_and_kind(tmp_path):
    history(**{SHA: submitted(NUMBER), OTHER_SHA: submitted(OTHER_NUMBER)})
    other = pdf(tmp_path, "다른 접수증.pdf")
    slip = pdf(tmp_path, "납부서.pdf")
    received.record({"receipt_no": OTHER_NUMBER, "receipt": other})
    received.record({"receipt_no": NUMBER, "receipt": pdf(tmp_path, "접수증.pdf"), "payment": slip})
    again = pdf(tmp_path, "접수증 (2).pdf")
    received.record({"receipt_no": NUMBER, "receipt": again})
    assert sorted(entries()) == sorted([(OTHER_SHA, "접수증", other), (SHA, "납부서", slip), (SHA, "접수증", again)])


def test_both_installment_slips_are_kept_and_replaced_together(tmp_path):
    history(**{SHA: submitted(NUMBER)})
    old = [pdf(tmp_path, f"옛 납부서 {n}.pdf") for n in (1, 2)]
    new = [pdf(tmp_path, f"새 납부서 {n}.pdf") for n in (1, 2)]
    received.record({"receipt_no": NUMBER, "payment": old[0], "payment_2": old[1]})
    received.record({"receipt_no": NUMBER, "payment": new[0], "payment_2": new[1]})
    assert entries() == [(SHA, "납부서", new[0]), (SHA, "납부서", new[1])]


def test_partial_slips_do_not_erase_the_earlier_ones(tmp_path):
    """다시 받다가 둘째 납부서를 못 받으면 앞서 받은 둘째 납부서의 기록을 잃지 않는다."""
    history(**{SHA: submitted(NUMBER)})
    old = [pdf(tmp_path, f"옛 납부서 {n}.pdf") for n in (1, 2)]
    new = pdf(tmp_path, "새 납부서 1.pdf")
    received.record({"receipt_no": NUMBER, "payment": old[0], "payment_2": old[1]})
    received.record({"receipt_no": NUMBER, "payment": new, "payment_error": "납부서 2번째를 받지 못했습니다"})
    assert entries() == [(SHA, "납부서", old[0]), (SHA, "납부서", old[1]), (SHA, "납부서", new)]


@pytest.mark.parametrize("case", ["이력 없음", "제출 중", "접수번호가 두 파일에", "다른 접수번호"])
def test_nothing_is_recorded_unless_the_receipt_number_names_one_filing(tmp_path, case):
    if case == "제출 중":
        history(**{SHA: {"status": "submitting"}})
    elif case == "접수번호가 두 파일에":
        history(**{SHA: submitted(NUMBER), OTHER_SHA: submitted(NUMBER)})
    elif case == "다른 접수번호":
        history(**{SHA: submitted(OTHER_NUMBER)})
    received.record({"receipt_no": NUMBER, "receipt": pdf(tmp_path, "접수증.pdf")})
    assert not store().exists()


@pytest.mark.parametrize("known", [True, False])
def test_reused_file_name_no_longer_points_to_the_earlier_filing(tmp_path, known):
    """앞 신고의 접수증을 옮긴 뒤 같은 이름으로 다른 신고의 접수증이 오면, 앞 신고 기록이 남의 파일을 가리키면 안 된다."""
    history(**{SHA: submitted(NUMBER)} | ({OTHER_SHA: submitted(OTHER_NUMBER)} if known else {}))
    path = pdf(tmp_path, "가상님 접수증.pdf")
    received.record({"receipt_no": NUMBER, "receipt": path})
    received.record({"receipt_no": OTHER_NUMBER, "receipt": path})
    assert entries() == ([(OTHER_SHA, "접수증", path)] if known else [])


def test_missing_or_doubtful_files_are_not_recorded(tmp_path):
    history(**{SHA: submitted(NUMBER)})
    earlier = pdf(tmp_path, "앞서 받은 접수증.pdf")
    received.record({"receipt_no": NUMBER, "receipt": earlier})
    received.record({"receipt_no": NUMBER, "receipt": pdf(tmp_path, "남의 것일 수 있는.pdf"),
                     "payment": str(tmp_path / "없는 납부서.pdf")}, doubtful={"receipt"})
    assert entries() == [(SHA, "접수증", earlier)]


def test_broken_record_is_started_again_but_unknown_version_is_left_alone(tmp_path, capsys):
    history(**{SHA: submitted(NUMBER)})
    path = pdf(tmp_path, "접수증.pdf")
    store().write_text('{"version": 1, "fil', encoding="utf-8")
    received.record({"receipt_no": NUMBER, "receipt": path})
    assert entries() == [(SHA, "접수증", path)]
    newer = '{"version": 2, "files": []}'
    store().write_text(newer, encoding="utf-8")
    received.record({"receipt_no": NUMBER, "receipt": path})
    assert store().read_text(encoding="utf-8") == newer
    assert "위치를 기록하지 못했습니다" in capsys.readouterr().out


def test_interrupted_write_keeps_the_old_record_and_leaves_no_temporary(tmp_path, monkeypatch, capsys):
    history(**{SHA: submitted(NUMBER)})
    received.record({"receipt_no": NUMBER, "receipt": pdf(tmp_path, "접수증.pdf")})
    before = store().read_bytes()
    files = sorted(p.name for p in checkpoint.root().iterdir())

    def fail(*args):
        raise PermissionError("가상: 다른 프로그램이 읽는 중")

    monkeypatch.setattr(received.os, "replace", fail)
    monkeypatch.setattr(received.time, "sleep", lambda seconds: None)
    received.record({"receipt_no": NUMBER, "receipt": pdf(tmp_path, "새 접수증.pdf")})  # 예외가 나오지 않는다
    assert store().read_bytes() == before
    assert sorted(p.name for p in checkpoint.root().iterdir()) == files
    assert "위치를 기록하지 못했습니다" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 전용 파일 잠금")
def test_recording_works_with_the_real_lock_even_during_another_filing(tmp_path, monkeypatch):
    monkeypatch.setattr(received, "_locked", REAL_LOCK)
    history(**{SHA: submitted(NUMBER)})
    path = pdf(tmp_path, "접수증.pdf")
    with checkpoint.locked():  # 다른 신고가 진행 중이어도 위치 기록은 따로 잠근다
        received.record({"receipt_no": NUMBER, "receipt": path})
    assert entries() == [(SHA, "접수증", path)]


# ---- 명령(conversion.main)에서: 이름을 바꾼 뒤의 경로를 적고, 실패해도 결과는 그대로다 ----

def _run_receipt(tmp_path, monkeypatch, capsys, name: str = "가상인님 신고접수증.pdf") -> tuple[int, dict]:
    monkeypatch.setattr(conversion.runlog, "recording", lambda command: _null())
    monkeypatch.setattr(conversion, "fetch_receipts", lambda number, out, tax: {
        "receipt_no": number, "receipt": pdf(tmp_path, f"{number}.pdf")})
    monkeypatch.setattr(receipt_name, "suggested_name", lambda path: name)
    code = conversion.main(["receipt", NUMBER, str(tmp_path), "증여세"])
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("RESULT ")  # 신고 창과 일괄 신고가 마지막 줄을 읽는다
    return code, json.loads(last[7:])


def test_receipt_command_records_the_renamed_path_by_receipt_number(tmp_path, monkeypatch, capsys):
    history(**{SHA: submitted(NUMBER)})
    code, result = _run_receipt(tmp_path, monkeypatch, capsys)
    renamed = str(tmp_path / "가상인님 신고접수증.pdf")
    assert (code, result) == (0, {"receipt_no": NUMBER, "receipt": renamed})
    assert entries() == [(SHA, "접수증", renamed)]


def test_file_read_as_another_kind_is_not_recorded(tmp_path, monkeypatch, capsys):
    history(**{SHA: submitted(NUMBER)})
    code, result = _run_receipt(tmp_path, monkeypatch, capsys, "가상인님 증여세 납부서 (12월 31일까지 납부).pdf")
    assert code == 0 and "접수증로 읽지 않았습니다" in result["rename_error"]
    assert not store().exists()


def test_run_command_does_not_record_a_file_with_another_name(user_says_yes, tmp_path, monkeypatch, capsys):
    history(**{SHA: submitted(NUMBER)})
    filing = tmp_path / "synthetic.01"
    filing.write_bytes(b"01G101500")
    monkeypatch.setattr(conversion.runlog, "recording", lambda command: _null())
    monkeypatch.setattr(conversion, "prepare", lambda tax, path: [])
    monkeypatch.setattr(conversion, "_owner", lambda path: "가상인")
    monkeypatch.setattr(conversion, "wait_for_user_submit", lambda path, out: {
        "receipt_no": NUMBER, "receipt": pdf(tmp_path, "받은 접수증.pdf")})
    monkeypatch.setattr(receipt_name, "suggested_name", lambda path: "다른인님 신고접수증.pdf")
    assert conversion.main(["run", "증여세", str(filing), str(tmp_path)]) == 0
    assert not store().exists()


def test_unrenamed_but_certain_file_is_recorded_under_its_received_name(tmp_path, monkeypatch, capsys):
    """파일명변경기가 없어 이름만 못 바꿨으면 접수번호로 이 신고의 것이 확실하므로 받은 이름으로 적는다."""
    history(**{SHA: submitted(NUMBER)})

    def missing(path):
        raise receipt_name.RenameUnavailable("설치본이 없습니다")

    monkeypatch.setattr(conversion.runlog, "recording", lambda command: _null())
    monkeypatch.setattr(conversion, "fetch_receipts", lambda number, out, tax: {
        "receipt_no": number, "receipt": pdf(tmp_path, f"{number}.pdf")})
    monkeypatch.setattr(receipt_name, "suggested_name", missing)
    assert conversion.main(["receipt", NUMBER, str(tmp_path), "증여세"]) == 0
    assert entries() == [(SHA, "접수증", str(tmp_path / f"{NUMBER}.pdf"))]


def test_recording_failure_does_not_change_the_result(tmp_path, monkeypatch, capsys):
    history(**{SHA: submitted(NUMBER)})

    @contextmanager
    def broken():
        raise OSError("가상: 잠금 실패")
        yield

    monkeypatch.setattr(received, "_locked", broken)
    code, result = _run_receipt(tmp_path, monkeypatch, capsys)
    assert (code, result) == (0, {"receipt_no": NUMBER, "receipt": str(tmp_path / "가상인님 신고접수증.pdf")})
    assert not store().exists()
