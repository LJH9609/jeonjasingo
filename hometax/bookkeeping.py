"""가상 기장 자료 전용. 외부 조회·저장 없이 독립 기준 목록과 받은 묶음을 대조한다.

증빙 번호는 종류 안에서, 거래 번호는 고객의 전 기간·종류·방향에 걸쳐 유일한
가상 표지다. 실제 화면이나 파일에서 이 정보를 얻을 수 있다고 가정하지 않는다.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
import re

from .comparison import SAME, verdict

SOURCES = ("전자세금계산서", "계산서", "카드", "현금영수증")
SIDES = ("매입", "매출")
GROUPS = tuple((source, side) for source in SOURCES for side in SIDES)


@dataclass(frozen=True)
class Scope:
    client: str = field(repr=False)
    start: date
    end: date


@dataclass(frozen=True, repr=False)
class Entry:
    client: str
    day: date
    source: str
    side: str
    document: str
    trade: str
    partner: str
    amount: int
    state: str
    original: str | None = None


@dataclass(frozen=True)
class Batch:
    scope: Scope
    source: str
    side: str
    rows: tuple[Entry, ...] = field(repr=False)


@dataclass(frozen=True)
class Review:
    issues: tuple[str, ...]
    totals: dict[str, int] | None


def _token(value: object) -> bool:
    # 대소문자·공백·가림표를 임의 보정하지 않는다.
    return type(value) is str and re.fullmatch(r"[A-Z][A-Z0-9-]*", value) is not None


def _valid_scope(scope: Scope) -> bool:
    return (
        isinstance(scope, Scope) and _token(scope.client)
        and type(scope.start) is date and type(scope.end) is date
        and scope.start <= scope.end
    )


def _index(scope: Scope, batches: tuple[Batch, ...], label: str, issues: list[str]):
    groups = Counter()
    documents = {}
    occurrences = Counter()
    changes = []
    trades = defaultdict(list)
    candidates = defaultdict(list)
    for number, batch in enumerate(batches, 1):
        if not isinstance(batch, Batch) or (batch.source, batch.side) not in GROUPS:
            issues.append(f"{label} {number}번 묶음 구분 미확인")
            continue
        group = batch.source, batch.side
        groups[group] += 1
        prefix = f"{label} {batch.source} {batch.side}"
        if not _valid_scope(batch.scope) or batch.scope != scope:
            issues.append(f"{prefix} 고객 또는 기간 불일치")
        if not isinstance(batch.rows, tuple):
            issues.append(f"{prefix} 수집 결과 미확인")
            continue
        for position, row in enumerate(batch.rows, 1):
            where = f"{prefix} {position}행"
            if not isinstance(row, Entry):
                issues.append(f"{where} 자료 미확인")
                continue
            if not _token(row.client) or verdict(scope.client, row.client) != SAME:
                issues.append(f"{where} 고객 미확인 또는 불일치")
            if type(row.day) is not date or not scope.start <= row.day <= scope.end:
                issues.append(f"{where} 날짜 미확인 또는 기간 밖")
            if (row.source, row.side) != group:
                issues.append(f"{where} 증빙 종류 또는 매입·매출 불일치")
            if _token(row.document):
                occurrences[batch.source, row.document] += 1
            if row.state in ("취소", "수정"):
                changes.append((where, batch.source, batch.side, row))
            elif row.state != "정상" or row.original is not None:
                issues.append(f"{where} 상태 또는 원거래 연결 검토")
            if type(row.amount) is not int or row.amount <= 0:
                issues.append(f"{where} 금액 검토")
                continue
            if not all(_token(v) for v in (row.document, row.trade, row.partner)):
                issues.append(f"{where} 증빙·거래·거래처 식별 불명확")
                continue
            key = batch.source, row.document
            if key in documents:
                issues.append(f"{where} 증빙 번호 중복 ({documents[key][0]})")
            else:
                documents[key] = where, row
            trades[row.trade].append(where)
            if type(row.day) is date:
                candidates[row.day, row.partner, row.amount].append(where)

    # 원거래가 나중에 오거나 다른 묶음에 있어도 입력 순서로 짝짓지 않는다.
    for where, source, side, row in changes:
        target = documents.get((source, row.original)) if _token(row.original) else None
        if (
            target and occurrences[source, row.original] == 1
            and target[1].state == "정상" and target[1].original is None
            and target[1].side == row.side == side and target[1].source == row.source == source
            and target[1].client == row.client == scope.client and target[1].partner == row.partner
        ):
            detail = f"원거래 후보 {target[0]}"
        else:
            detail = "원거래 미확인"
        issues.append(f"{where} {row.state} 검토 ({detail})")

    for group in GROUPS:
        if groups[group] != 1:
            reason = "누락" if not groups[group] else "중복"
            issues.append(f"{label} {group[0]} {group[1]} 묶음 {reason}")
    for index, reason in ((trades, "거래 번호 중복"), (candidates, "같은 날짜·거래처·금액")):
        for positions in index.values():
            if len(positions) > 1:
                issues.append(f"{reason} 검토 ({', '.join(positions)})")
    return documents


def verify(scope: Scope, expected: tuple[Batch, ...], received: tuple[Batch, ...]) -> Review:
    """기준·수집 양쪽 모두 여덟 묶음을 명시한다. 하나라도 불명확하면 합계 전체를 보류한다."""
    if not _valid_scope(scope):
        return Review(("요청 고객 또는 기간 미확인",), None)
    if not isinstance(expected, tuple) or not isinstance(received, tuple):
        return Review(("기준 또는 수집 목록 미확인",), None)
    issues = []
    reference = _index(scope, expected, "기준", issues)
    actual = _index(scope, received, "수집", issues)
    for key, (where, row) in reference.items():
        if key not in actual:
            issues.append(f"{where} 수집 누락")
        elif actual[key][1] != row:
            issues.append(f"{where} 및 {actual[key][0]} 내용 불일치")
    for key, (where, _) in actual.items():
        if key not in reference:
            issues.append(f"{where} 기준에 없는 증빙")
    if issues:
        return Review(tuple(issues), None)
    totals = dict.fromkeys(SIDES, 0)
    for _, row in actual.values():
        totals[row.side] += row.amount
    return Review((), totals)
