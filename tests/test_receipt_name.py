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


def test_rename_failure_keeps_file_and_prints_reason(monkeypatch, tmp_path, capsys):
    pdf = tmp_path / "접수증.pdf"
    pdf.write_bytes(b"%PDF")

    def fail(_):
        raise rn.RenameUnavailable("파일명변경기 공통 OCR 0.2.0 설치본이 없습니다(x)")

    monkeypatch.setattr(rn, "suggested_name", fail)
    assert rn.rename_receipt(pdf) == pdf
    assert pdf.exists()
    assert capsys.readouterr().out == "이름 바꾸기 못 함(접수증.pdf): 파일명변경기 공통 OCR 0.2.0 설치본이 없습니다(x)\n"


def test_rename_adds_number_when_name_exists(monkeypatch, tmp_path):
    pdf = tmp_path / "접수증.pdf"
    pdf.write_bytes(b"%PDF")
    (tmp_path / "홍길동님 접수증.pdf").write_bytes(b"old")
    monkeypatch.setattr(rn, "suggested_name", lambda _: "홍길동님 접수증.pdf")
    assert rn.rename_receipt(pdf) == tmp_path / "홍길동님 접수증 (2).pdf"
