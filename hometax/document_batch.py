"""선택한 과거 신고 문서를 검증·저장하는 오프라인 처리부. 로그인·조회·제출 경로 없음."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
import errno
from functools import partial
from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import pymupdf

from .receipt_name import OUTPUT_KINDS, RenameUnavailable, check_name
from .split import signals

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

    @property
    def message(self) -> str:
        return {
            "saved": "저장했습니다.",
            "verified": "기존 파일을 확인했습니다.",
            "missing": "선택한 문서 또는 대조 자료가 없습니다.",
            "conflict": "기존 파일을 확인할 수 없어 그대로 두었습니다.",
            "unreadable": "본문을 판독할 수 없습니다.",
            "mismatch": "선택한 문서와 받은 자료가 다릅니다.",
            "invalid": "정상 PDF가 아닙니다.",
            "link_unsupported": "하드 링크를 지원하지 않아 저장하지 못했습니다. 지원하는 폴더를 선택하세요.",
            "error": "문서를 읽거나 저장하지 못했습니다.",
        }[self.status]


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


def _store(key, read, path, validate):
    if path.is_symlink():
        return "conflict"
    if path.exists():
        if not path.is_file():
            return "conflict"
        return "conflict" if validate(path.read_bytes()) else "verified"

    data = read(key)
    if data is None:
        return "missing"
    problem = validate(data)
    if problem:
        return problem

    path.parent.mkdir(parents=True, exist_ok=True)
    # 같은 폴더에서 완성한 파일만 공개한다. 먼저 생긴 파일은 교체하지 않는다.
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temp:
        temp.write(data)
        temp.close()
        # 본문 검증이 끝난 바이트를 저장 과정에서 바꾸지 않았는지만 확인한다.
        if Path(temp.name).read_bytes() != data:
            return "error"
        try:
            os.link(temp.name, path)
        except FileExistsError:
            return "conflict"
        except OSError as exc:
            if exc.errno in (errno.ENOTSUP, errno.ENOSYS) or getattr(exc, "winerror", None) in (1, 50):
                return "link_unsupported"
            raise
    return "saved" if path.read_bytes() == data else "error"


def _by_hash(data, expected):
    if sha256(data).hexdigest() != expected:
        return "mismatch"
    return None if _valid(data) else "invalid"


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
    plan = _plan(selected, start, end, inventory)
    validators = {
        key: None if expected is None else partial(_by_hash, expected=expected)
        for key, expected in plan.items()
    }
    return _execute(validators, read, folder)


def _execute(validators, read, folder):
    results = []
    for key, validate in validators.items():
        path = folder / _filename(key)
        try:
            status = "missing" if validate is None else _store(key, read, path, validate)
        except Exception:
            status = "error"
        results.append(Result(key, status, path))
    return results


def _sample_problem(data, *, key, due):
    """가상 한 쪽 양식 전용. 실제 접수번호 위치나 실제 문서 형식을 가정하지 않는다."""
    if not _valid(data):
        return "invalid"
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if len(doc) != 1:
            return "unreadable"
        rows = doc[0].get_text().splitlines()
    if len(rows) not in (5, 6) or rows[0] != "SAMPLE-V1":
        return "unreadable"
    filing = key.filing
    if rows[1:3] != [filing.receipt, filing.filed.isoformat()]:
        return "mismatch"
    if key.kind == "report":
        info = signals(rows[3:])
        if (len(rows) != 5 or not info["first"] or not info["name"]
                or rows[3] != info["title"]):
            return "unreadable"
        if info["name"] != filing.client or rows[4] != f"성명 {filing.client} 주민등록번호":
            return "mismatch"
        return None
    title, owner = rows[3:5]
    if title != KINDS[key.kind] or owner != f"성명 {filing.client}":
        return "mismatch"
    if due is None:
        if len(rows) != 5:
            return "unreadable"
    elif len(rows) != 6 or rows[5] != due.isoformat():
        return "mismatch"
    # 기존 검사에는 경로 대신 본문에서 얻은 성명·종류·기한만 넘긴다.
    label = f"{owner.removeprefix('성명 ')}님 {title}"
    if due is not None:
        label += f" {rows[5]}까지 납부"
    try:
        check_name(label, filing.client, KINDS[key.kind])
    except RenameUnavailable:
        return "unreadable"
    return None


def collect_samples(
    selected: Sequence[Document],
    start: date,
    end: date,
    payment_dates: Mapping[Filing, Sequence[date]],
    read: Callable[[Document], bytes | None],
    folder: Path,
) -> list[Result]:
    """최초 수령을 가상 PDF로 시험한다. 기한 목록은 수령 전 별도 자료로 확정한다.

    납부서를 선택하면 그 건의 모든 회차를 명시해야 한다. 빠진 회차를 임의로 추가하지 않는다.
    기존 파일도 매번 본문을 대조한다. 독립된 원본 해시가 있는 경우에는 collect를 쓴다.
    """
    plan = _plan(selected, start, end, {})
    if any(not re.fullmatch("[가-힣]{2,5}", key.filing.client)
           or not re.fullmatch("[A-Za-z0-9-]+", key.filing.receipt) for key in plan):
        raise ValueError("가상 자료의 온전한 성명과 접수번호가 필요합니다.")
    for filing in {key.filing for key in plan if key.kind == "payment"}:
        dates = tuple(payment_dates.get(filing, ()))
        parts = {key.part for key in plan if key.filing == filing and key.kind == "payment"}
        if (not dates or any(type(d) is not date for d in dates)
                or tuple(sorted(set(dates))) != dates or parts != set(range(1, len(dates) + 1))):
            raise ValueError("납부기한과 선택한 납부서 회차를 모두 확인하세요.")
        for part, due in enumerate(dates, 1):
            plan[Document(filing, "payment", part)] = due

    validators = {key: partial(_sample_problem, key=key, due=due) for key, due in plan.items()}
    return _execute(validators, read, folder)
