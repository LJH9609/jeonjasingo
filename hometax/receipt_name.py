"""접수증 PDF 이름을 파일명변경기(이 저장소와 같은 폴더의 `파일명변경기`)의 판별대로 바꾼다.

파일명변경기 위치와 공통 OCR 버전을 코드에 박지 않는다. 위치는 이 저장소의 형제 폴더(두 PC
모두 깃허브 동기화 폴더의 `프로그램\\파일명변경기`), 환경변수 `YANGDOSEOKSA_RENAMER_DIR`이
있으면 그 폴더다. 버전은 파일명변경기 코드의 `OCR_CORE_VERSION`을 읽어 그 설치본
(`%LOCALAPPDATA%\\OCR\\renamer\\versions\\<버전>`)으로 돌린다. 파일명변경기가 공통 OCR을
올리면 이 프로그램도 따라간다.

넘겨받기 약속은 docs/handoff-renamer.md다. 판별하지 못했거나, 읽은 성명이 신고인과 다르거나, 서식이 접수증·납부서가
아니거나, 납부서 이름에 납부기한이 없거나(2026-12-23), 이름을 바꾸지 못하면 파일 이름은 그대로 두고 무엇이 빠졌는지 알린다. 조용히 완료로 넘어가지 않는다:
부른 쪽은 그 신고를 「접수됨·후속 확인 필요」로 표시한다(2026-12-11).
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


class NotThisFiling(RenameUnavailable):
    """읽은 성명이나 서식이 이 신고의 것과 다르다. 이름만 못 바꾼 것과 달리 남의 파일일 수 있다."""


DUE_DATE_MARK = "까지 납부"  # 파일명변경기 PdfItem.filename(include_due_date=True)가 납부기한을 붙인 모양


def check_name(name: str, owner: str = "", kind: str = "") -> None:
    """파일명변경기가 정한 이름이 이 신고의 것인지 본다. owner는 신고 파일의 신고인 성명, kind는 「접수증」·「납부서」."""
    if owner and not name.startswith(f"{owner}님 "):
        raise NotThisFiling(f"파일명변경기가 읽은 이름({name})의 성명이 신고인({owner})과 다릅니다")
    if kind and kind not in name:
        raise NotThisFiling(f"파일명변경기가 이 파일을 {kind}로 읽지 않았습니다({name})")
    # 납부서는 이름의 납부기한으로 분납 두 장을 구별한다(docs/handoff-renamer.md 4절). 기한을 못 읽은 이름으로 바꾸면
    # 「…납부서.pdf」·「…납부서 (2).pdf」가 되어 구별할 수 없으므로 받은 이름(몇 번째 납부서인지 남아 있다)을 그대로 둔다.
    if kind == "납부서" and DUE_DATE_MARK not in name:
        raise RenameUnavailable(f"납부서에서 납부기한을 읽지 못해 이름을 바꾸지 않았습니다({name}). 신고는 접수됐고 "
                                "납부서 PDF는 받은 이름 그대로 있습니다. 다시 제출하지 말고 납부서를 열어 납부기한을 확인하세요")


def rename_receipt(pdf: Path, owner: str = "", kind: str = "") -> Path:
    """같은 폴더 안에서 이름만 바꾼다. 같은 이름이 있으면 (2), (3)…을 붙인다(파일명변경기와 같음).
    판별하지 못하거나 이름이 이 신고의 것이 아니거나 바꾸지 못하면 ``RenameUnavailable``(파일 이름은 그대로)."""
    name = suggested_name(pdf)
    check_name(name, owner, kind)
    target = pdf.with_name(name)
    index = 2
    while target.exists():
        target = pdf.with_name(f"{Path(name).stem} ({index}){Path(name).suffix}")
        index += 1
    try:
        return pdf.rename(target)
    except OSError as exc:
        raise RenameUnavailable(f"이름을 바꾸지 못했습니다({exc})") from None


OUTPUT_KINDS = {"receipt": "접수증", "payment": "납부서"}


def output_keys(saved: dict) -> list[str]:
    """saved에서 받은 파일의 경로가 든 칸: 접수증(receipt)·납부서(payment, payment_2…)."""
    return [k for k in saved if k == "receipt" or k.startswith("payment") and k != "payment_error"]


def rename_outputs(saved: dict, owner: str = "", doubtful: set | None = None) -> list[str]:
    """saved의 접수증(receipt)·납부서(payment, payment_2…) 경로를 파일명변경기 이름으로 바꾸고 saved를 고친다.
    파일이 없거나 바꾸지 못한 것은 그대로 두고 사유 목록을 돌려준다(빈 목록이면 모두 바꿨다).
    doubtful을 주면 이 신고의 것이 아닐 수 있는 칸 이름을 거기에 담는다."""
    problems = []
    for key in output_keys(saved):
        kind = OUTPUT_KINDS["receipt" if key == "receipt" else "payment"]
        path = Path(saved[key])
        if not path.is_file():
            problems.append(f"{kind} 파일이 없습니다({path})")
            continue
        try:
            renamed = rename_receipt(path, owner, kind)
        except RenameUnavailable as exc:
            problems.append(f"{kind} {path.name}: {exc}")
            if doubtful is not None and isinstance(exc, NotThisFiling):
                doubtful.add(key)
            continue
        saved[key] = str(renamed)
        print(f"{kind}: {renamed}", flush=True)
    for problem in problems:
        print(f"이름 바꾸기 못 함: {problem}", flush=True)
    return problems


# 접수증·납부서를 둘 사건 폴더의 마지막 위치(tax-case-folder 스킬 폴더 표준, 2026-12-22 결정). 세목마다 다르다.
FINAL_FOLDERS = {
    "양도소득세": "OUT\\00. 최종본",
    "지방소득세": "OUT\\00. 최종본",  # 위택스 양도소득분: 국세와 같은 양도 사건 폴더
    "증여세": "OUT\\5. 납세자 발송본",
    "상속세": "OUT\\01. 상속세 신고서, 납부서",
}


def rename_hint(tax: str = "") -> str:
    """이름을 바꾸지 못했을 때 사용자에게 줄 안내. 세목을 모르면 세목별 위치를 모두 적는다."""
    if tax in FINAL_FOLDERS:
        where = f"사건 폴더 {FINAL_FOLDERS[tax]}"
        if tax == "증여세":
            where += "(이름은 증여 단계 폴더 규칙: [수증자] YYMMDD 증여세 납부서, 접수증(증여자 증여).pdf)"
        elif tax == "상속세":
            where += "(같이 낸 증여세는 02. 증여세 신고서, 납부서)"
    else:
        where = "사건 폴더의 마지막 위치(양도 OUT\\00. 최종본, 증여 OUT\\5. 납세자 발송본, 상속 OUT\\01. 상속세 신고서, 납부서)"
    return f"파일명변경기로 직접 바꾸고 {where}에 두세요."
