"""선택한 과거 신고 문서를 검증·저장하는 오프라인 처리부. 로그인·조회·제출 경로 없음."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import pymupdf

from .checkpoint import digest
from .receipt_name import OUTPUT_KINDS

KINDS = {"report": "신고서", **OUTPUT_KINDS}


@dataclass(frozen=True)
class Filing:
    client: str = field(repr=False)
    receipt: str = field(repr=False)
    filed: date


@dataclass(frozen=True)
class Document:
    filing: Filing
    kind: str
    part: int = 1


@dataclass(frozen=True)
class Result:
    document: Document
    status: str
    path: Path = field(repr=False)


def _plan(selected, start, end, inventory):
    if not selected or type(start) is not date or type(end) is not date or start > end:
        raise ValueError("대상 문서와 접수일 범위를 지정하세요.")
    filings = {}
    plan = {}
    hashes = set()
    for key in selected:
        filing = key.filing
        if any(
            not isinstance(s, str) or not s or s != s.strip()
            for s in (filing.client, filing.receipt)
        ):
            raise ValueError("고객과 접수 건을 구분할 식별자가 필요합니다.")
        if type(filing.filed) is not date or not start <= filing.filed <= end:
            raise ValueError("선택 기간 밖의 신고가 있습니다.")
        if filings.setdefault(filing.receipt, filing) != filing:
            raise ValueError("같은 접수 건의 고객 또는 접수일이 다릅니다.")
        if (
            key.kind not in KINDS
            or type(key.part) is not int
            or key.part < 1
            or (key.kind != "payment" and key.part != 1)
        ):
            raise ValueError("문서 종류 또는 납부서 순번을 확인하세요.")
        expected = inventory.get(key)
        if expected is not None:
            if not re.fullmatch("[0-9a-f]{64}", expected) or expected in hashes:
                raise ValueError("원본 대조값이 잘못됐거나 여러 문서에 중복됐습니다.")
            hashes.add(expected)
        if key in plan:
            raise ValueError("같은 문서를 여러 번 선택했습니다.")
        plan[key] = expected
    return plan


def _filename(key):
    # 식별자를 경로에 직접 넣지 않는다. 같은 접수 건의 파일명은 재실행해도 같다.
    token = sha256(key.filing.receipt.encode()).hexdigest()
    suffix = "" if key.part == 1 else f"_{key.part}"
    return f"{token}_{KINDS[key.kind]}{suffix}.pdf"


def _valid(data):
    if not data.startswith(b"%PDF-"):
        return False
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            return doc.is_pdf and not doc.needs_pass and not doc.is_repaired and len(doc) > 0
    except ValueError, RuntimeError, pymupdf.FileDataError:
        return False


def _store(key, expected, read, path):
    if expected is None:
        return "missing"
    if path.is_symlink():
        return "conflict"
    if path.exists():
        if not path.is_file():
            return "conflict"
        data = path.read_bytes()
        return "verified" if sha256(data).hexdigest() == expected and _valid(data) else "conflict"

    data = read(key)
    if data is None:
        return "missing"
    if sha256(data).hexdigest() != expected:
        return "mismatch"
    if not _valid(data):
        return "invalid"

    path.parent.mkdir(parents=True, exist_ok=True)
    # 같은 폴더에서 완성한 파일만 공개한다. 먼저 생긴 파일은 교체하지 않는다.
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temp:
        temp.write(data)
        temp.close()
        if digest(Path(temp.name)) != expected:
            return "error"
        try:
            os.link(temp.name, path)
        except FileExistsError:
            return "conflict"
    return "saved" if digest(path) == expected else "error"


def collect(
    selected: Sequence[Document],
    start: date,
    end: date,
    inventory: Mapping[Document, str],
    read: Callable[[Document], bytes | None],
    folder: Path,
) -> list[Result]:
    """선택한 문서별로 한 결과를 돌려준다. 기간은 양 끝을 포함한다.

    inventory는 read와 독립적으로 확인한 문서별 SHA-256이다. 원본 근거가 없으면
    읽지도 않는다. read는 한 문서의 바이트만 제공하며 예외 원문은 결과에 남기지 않는다.
    """
    results = []
    for key, expected in _plan(selected, start, end, inventory).items():
        path = folder / _filename(key)
        try:
            status = _store(key, expected, read, path)
        except Exception:
            status = "error"
        results.append(Result(key, status, path))
    return results
