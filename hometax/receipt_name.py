"""접수증 PDF 이름을 파일명변경기(이 저장소와 같은 폴더의 `파일명변경기`)의 판별대로 바꾼다.

파일명변경기 위치와 공통 OCR 버전을 코드에 박지 않는다. 위치는 이 저장소의 형제 폴더(두 PC
모두 깃허브 동기화 폴더의 `프로그램\\파일명변경기`), 환경변수 `YANGDOSEOKSA_RENAMER_DIR`이
있으면 그 폴더다. 버전은 파일명변경기 코드의 `OCR_CORE_VERSION`을 읽어 그 설치본
(`%LOCALAPPDATA%\\OCR\\renamer\\versions\\<버전>`)으로 돌린다. 파일명변경기가 공통 OCR을
올리면 이 프로그램도 따라간다. 판별하지 못하면 이름을 그대로 두고 사유를 한 줄 출력한다.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path

RENAMER_DIR_ENV = "YANGDOSEOKSA_RENAMER_DIR"
RENAMER_SCRIPT = "pdf파일명변경기.py"


class RenameUnavailable(Exception):
    """이름을 판별하지 못했다. ``str(exc)``가 사유다."""


def renamer_dir() -> Path:
    override = os.environ.get(RENAMER_DIR_ENV)
    return Path(override) if override else Path(__file__).resolve().parents[2] / "파일명변경기"


def runtime_root() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "OCR" / "renamer"


def renamer_version(app: Path) -> str:
    """파일명변경기 코드의 ``OCR_CORE_VERSION = "x.y.z"``."""
    script = app / RENAMER_SCRIPT
    try:
        tree = ast.parse(script.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeError):
        raise RenameUnavailable(f"파일명변경기를 찾지 못했습니다({script})") from None
    for node in tree.body:
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "OCR_CORE_VERSION"
                                                 for t in node.targets)
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            return node.value.value
    raise RenameUnavailable(f"파일명변경기의 공통 OCR 버전을 읽지 못했습니다({script})")


def suggested_name(pdf: Path) -> str:
    """'성명님 서식명.pdf'. 판별하지 못하면 ``RenameUnavailable``."""
    app = renamer_dir()
    version = renamer_version(app)
    root = runtime_root()
    python = root / "versions" / version / "env" / "Scripts" / "python.exe"
    if not python.is_file():
        raise RenameUnavailable(f"파일명변경기 공통 OCR {version} 설치본이 없습니다({python})")
    env = dict(os.environ, OCR_CORE_RUNTIME_ROOT=str(root), OCR_CORE_EXPECTED_VERSION=version,
               OCR_CORE_EXPECTED_SCHEMA="1", PYTHONIOENCODING="utf-8")
    try:
        done = subprocess.run([str(python), "-X", "utf8", str(Path(__file__).with_name("_renamer_probe.py")),
                               str(app), str(pdf)], cwd=app, env=env, capture_output=True,
                              timeout=180, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        raise RenameUnavailable("파일명변경기 판별이 180초 안에 끝나지 않았습니다") from None
    except OSError as exc:
        raise RenameUnavailable(f"파일명변경기를 실행하지 못했습니다({exc})") from None
    lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
    if done.returncode or not lines:
        last = next((line.strip() for line in reversed(done.stderr.splitlines()) if line.strip()), "출력 없음")
        raise RenameUnavailable(f"파일명변경기 판별 실패(종료 코드 {done.returncode}, {last})")
    result = json.loads(lines[-1])
    if result.get("error") or not result.get("name"):
        raise RenameUnavailable(f"파일명변경기가 판별하지 못했습니다({result.get('error') or '이름 없음'})")
    return result["name"]


def rename_receipt(pdf: Path) -> Path:
    """같은 폴더 안에서 이름만 바꾼다. 같은 이름이 있으면 (2), (3)…을 붙인다(파일명변경기와 같음).
    판별하지 못하면 원래 경로를 돌려주고 사유를 출력한다(신고·접수는 이미 끝났으므로 멈추지 않는다)."""
    try:
        name = suggested_name(pdf)
    except RenameUnavailable as exc:
        print(f"이름 바꾸기 못 함({pdf.name}): {exc}", flush=True)
        return pdf
    target = pdf.with_name(name)
    index = 2
    while target.exists():
        target = pdf.with_name(f"{Path(name).stem} ({index}){Path(name).suffix}")
        index += 1
    return pdf.rename(target)
