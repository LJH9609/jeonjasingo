"""접수증 이름 바꾸기: 파일명변경기 위치·버전을 박지 않고, 판별 실패를 알린다."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hometax import receipt_name as rn


def _renamer(folder: Path, version: str = "9.9.9") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / rn.RENAMER_SCRIPT).write_text(f'X = 1\nOCR_CORE_VERSION = "{version}"\n', encoding="utf-8")
    return folder


def _runtime(local: Path, version: str = "9.9.9") -> Path:
    python = local / "OCR" / "renamer" / "versions" / version / "env" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    return python


def test_renamer_dir_is_sibling_folder_unless_overridden(monkeypatch, tmp_path):
    monkeypatch.delenv(rn.RENAMER_DIR_ENV, raising=False)
    assert rn.renamer_dir() == Path(rn.__file__).resolve().parents[2] / "파일명변경기"
    monkeypatch.setenv(rn.RENAMER_DIR_ENV, str(tmp_path))
    assert rn.renamer_dir() == tmp_path


def test_version_comes_from_renamer_code(tmp_path):
    assert rn.renamer_version(_renamer(tmp_path / "app", "0.2.0")) == "0.2.0"
    (tmp_path / "app" / rn.RENAMER_SCRIPT).write_text("OCR_CORE_VERSION = VERSION\n", encoding="utf-8")
    with pytest.raises(rn.RenameUnavailable, match="버전을 읽지 못했습니다"):
        rn.renamer_version(tmp_path / "app")
    with pytest.raises(rn.RenameUnavailable, match="파일명변경기를 찾지 못했습니다"):
        rn.renamer_version(tmp_path / "없음")


def test_missing_runtime_for_renamer_version(monkeypatch, tmp_path):
    monkeypatch.setenv(rn.RENAMER_DIR_ENV, str(_renamer(tmp_path / "app", "0.3.0")))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    with pytest.raises(rn.RenameUnavailable, match=r"공통 OCR 0\.3\.0 설치본이 없습니다"):
        rn.suggested_name(tmp_path / "a.pdf")


def _probe(monkeypatch, tmp_path, stdout: str, returncode: int = 0, stderr: str = ""):
    monkeypatch.setenv(rn.RENAMER_DIR_ENV, str(_renamer(tmp_path / "app")))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    python = _runtime(tmp_path / "local")
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    monkeypatch.setattr(rn.subprocess, "run", run)
    return python, calls


def test_probe_uses_renamer_version_runtime(monkeypatch, tmp_path):
    python, calls = _probe(monkeypatch, tmp_path, '{"name": "홍길동님 접수증.pdf", "error": ""}\n')
    assert rn.suggested_name(tmp_path / "a.pdf") == "홍길동님 접수증.pdf"
    command, kwargs = calls[0]
    assert command[0] == str(python)
    assert kwargs["env"]["OCR_CORE_EXPECTED_VERSION"] == "9.9.9"
    assert kwargs["cwd"] == tmp_path / "app"


@pytest.mark.parametrize(("stdout", "returncode", "stderr", "message"), [
    ("", 1, "Traceback\nRuntimeError: POLICY_BLOCKED\n", r"종료 코드 1, RuntimeError: POLICY_BLOCKED"),
    ('{"name": "", "error": "성명을 찾지 못함"}\n', 0, "", "판별하지 못했습니다\\(성명을 찾지 못함\\)"),
])
def test_probe_failure_has_reason(monkeypatch, tmp_path, stdout, returncode, stderr, message):
    _probe(monkeypatch, tmp_path, stdout, returncode, stderr)
    with pytest.raises(rn.RenameUnavailable, match=message):
        rn.suggested_name(tmp_path / "a.pdf")


def test_rename_failure_keeps_file_and_raises_instead_of_passing_silently(monkeypatch, tmp_path):
    pdf = tmp_path / "접수증.pdf"
    pdf.write_bytes(b"%PDF")

    def fail(_):
        raise rn.RenameUnavailable("파일명변경기 공통 OCR 0.2.0 설치본이 없습니다(x)")

    monkeypatch.setattr(rn, "suggested_name", fail)
    with pytest.raises(rn.RenameUnavailable, match="설치본이 없습니다"):
        rn.rename_receipt(pdf)
    assert pdf.exists()


@pytest.mark.parametrize("suggested,owner,kind,message", [
    ("김가상님 양도소득세 신고접수증.pdf", "이가상", "접수증", "신고인"),       # OCR이 다른 사람 성명을 읽음
    ("이가상님 양도소득세 신고접수증.pdf", "이가상", "납부서", "납부서로 읽지"),  # 납부서 자리에 접수증
])
def test_name_that_is_not_this_filing_is_refused(monkeypatch, tmp_path, suggested, owner, kind, message):
    pdf = tmp_path / "123-2026-1-1.pdf"
    pdf.write_bytes(b"%PDF")
    monkeypatch.setattr(rn, "suggested_name", lambda _: suggested)
    with pytest.raises(rn.RenameUnavailable, match=message):
        rn.rename_receipt(pdf, owner, kind)
    assert pdf.exists()


def test_rename_outputs_reports_every_missing_piece_and_renames_the_rest(monkeypatch, tmp_path, capsys):
    """약속(docs/handoff-renamer.md): 바꾼 것은 바꾸고, 빠진 것은 하나씩 사유와 함께 알린다."""
    receipt = tmp_path / "123-2026-1-1.pdf"
    slip = tmp_path / "123-2026-1-1_납부서.pdf"
    receipt.write_bytes(b"%PDF")
    slip.write_bytes(b"%PDF")
    names = {receipt.name: "이가상님 양도소득세 신고접수증.pdf"}

    def suggest(pdf):
        if pdf.name not in names:
            raise rn.RenameUnavailable("파일명변경기가 판별하지 못했습니다(자동 인식 실패: 성명)")
        return names[pdf.name]

    monkeypatch.setattr(rn, "suggested_name", suggest)
    saved = {"receipt_no": "123-2026-1-1", "receipt": str(receipt), "payment": str(slip),
             "payment_2": str(tmp_path / "없는 납부서.pdf")}
    problems = rn.rename_outputs(saved, "이가상")
    assert saved["receipt"] == str(tmp_path / "이가상님 양도소득세 신고접수증.pdf")
    assert saved["payment"] == str(slip)  # 바꾸지 못한 것은 이름 그대로
    assert len(problems) == 2
    assert "자동 인식 실패" in problems[0] and "없습니다" in problems[1]
    assert capsys.readouterr().out.count("이름 바꾸기 못 함") == 2


def test_rename_adds_number_when_name_exists(monkeypatch, tmp_path):
    pdf = tmp_path / "접수증.pdf"
    pdf.write_bytes(b"%PDF")
    (tmp_path / "홍길동님 접수증.pdf").write_bytes(b"old")
    monkeypatch.setattr(rn, "suggested_name", lambda _: "홍길동님 접수증.pdf")
    assert rn.rename_receipt(pdf) == tmp_path / "홍길동님 접수증 (2).pdf"


# ---- 납부서 이름에는 납부기한이 있어야 한다(2026-12-23 사용자 승인) ----

def test_payment_slip_name_without_due_date_is_not_renamed_and_says_the_filing_is_accepted(monkeypatch, tmp_path):
    """분납 두 장은 이름의 납부기한으로만 구별된다. 기한을 못 읽은 이름으로 바꾸면 「납부서.pdf」·「납부서 (2).pdf」가 된다."""
    slip = tmp_path / "123-2026-1-1_납부서.pdf"
    slip.write_bytes(b"%PDF")
    monkeypatch.setattr(rn, "suggested_name", lambda _: "이가상님 양도소득세 납부서.pdf")
    with pytest.raises(rn.RenameUnavailable, match="납부기한") as caught:
        rn.rename_receipt(slip, "이가상", "납부서")
    assert slip.read_bytes() == b"%PDF"  # 받은 PDF는 받은 이름 그대로 남는다
    assert not (tmp_path / "이가상님 양도소득세 납부서.pdf").exists()
    message = str(caught.value)
    assert "접수" in message and "다시 제출하지" in message  # 접수는 끝났고 재제출로 이끌지 않는다


def test_payment_slip_name_with_due_date_is_renamed_and_receipts_need_no_due_date(monkeypatch, tmp_path):
    slip = tmp_path / "123-2026-1-1_납부서.pdf"
    receipt = tmp_path / "123-2026-1-1.pdf"
    slip.write_bytes(b"%PDF")
    receipt.write_bytes(b"%PDF")
    names = {slip.name: "이가상님 양도소득세 납부서 (12월 31일까지 납부).pdf",
             receipt.name: "이가상님 양도소득세 신고접수증.pdf"}
    monkeypatch.setattr(rn, "suggested_name", lambda pdf: names[pdf.name])
    assert rn.rename_receipt(slip, "이가상", "납부서").name == names[slip.name]
    assert rn.rename_receipt(receipt, "이가상", "접수증").name == names[receipt.name]


def test_two_installment_slips_without_due_dates_stay_apart_and_are_reported(monkeypatch, tmp_path, capsys):
    first = tmp_path / "123-2026-1-1_납부서.pdf"
    second = tmp_path / "123-2026-1-1_납부서_2.pdf"
    receipt = tmp_path / "123-2026-1-1.pdf"
    for pdf in (first, second, receipt):
        pdf.write_bytes(b"%PDF")
    monkeypatch.setattr(rn, "suggested_name", lambda pdf: "이가상님 양도소득세 신고접수증.pdf" if pdf == receipt
                        else "이가상님 양도소득세 납부서.pdf")
    saved = {"receipt_no": "123-2026-1-1", "receipt": str(receipt), "payment": str(first), "payment_2": str(second)}
    problems = rn.rename_outputs(saved, "이가상")
    assert len(problems) == 2 and all("납부기한" in problem for problem in problems)
    assert saved["payment"] == str(first) and saved["payment_2"] == str(second)  # 몇 번째 납부서인지 이름에 남는다
    assert first.exists() and second.exists()
    assert saved["receipt"] == str(tmp_path / "이가상님 양도소득세 신고접수증.pdf")  # 접수증은 그대로 바꾼다
