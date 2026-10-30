"""신고 파일에서 과세표준·산출세액을 읽는다(요약 표시와 홈택스 제출 목록 대조용).

위치는 국세청 전자신고 파일설명서의 03 레코드(CP949 바이트, 누적 길이 기준)다.
- 증여세 G101500(2025년 10월 v2.0): 과세표준 179~191, 산출세액 197~209, 세대생략가산액 210~222, 분납 금액 429~441
- 상속세 G101000(2026년 2월): 과세표준 52~65, 산출세액 71~84, 세대생략가산액 85~98
- 양도소득세 C116300(V5.17): 03 합계 행(국내외분 Z·세율구분 00). Z·98은 지방소득세 행이다.
  국내외분 10, 세율구분 11~12, 과세표준 52~64, 산출세액 70~82, 분납(물납)할 세액 200~212.
  음수는 맨 앞에 '-'를 쓴다.
"""
from __future__ import annotations

from pathlib import Path

_TRANSFER = ("C116300", (9, 10), (10, 12), (51, 64), (69, 82))  # 서식코드, 국내외분, 세율구분, 과세표준, 산출세액
_INSTALLMENT = (199, 212)  # 양도소득세 03 합계 행의 분납(물납)할 세액(2026-10-29 실제 분납 신고 파일로 대조)
_GIFT_INSTALLMENT = (428, 441)  # 증여세 03 레코드 분납_금액(양도석사 gift_filing L03, 2026-10-30 실제 분납 신고 파일로 대조)
_SLICES = {  # 세목: (서식코드, 과세표준, 산출세액, 세대생략가산액)
    "증여세": ("G101500", (178, 191), (196, 209), (209, 222)),
    "상속세": ("G101000", (51, 65), (70, 84), (84, 98)),
}


def _number(record: bytes, span: tuple[int, int]) -> int:
    text = record[span[0]:span[1]].decode("ascii").strip() or "0"
    return -int(text[1:]) if text.startswith("-") else int(text)


def _records(data: bytes, form: str) -> list[bytes]:
    return [r for r in data.split(b"\r\n") if r[:2] == b"03" and r[2:9] == form.encode("ascii")]


def _transfer_total(data: bytes) -> bytes | None:
    form, area, rate, _, _ = _TRANSFER
    rows = [r for r in _records(data, form) if r[area[0]:area[1]] == b"Z" and r[rate[0]:rate[1]] == b"00"]
    return rows[0] if len(rows) == 1 else None


def installment(filing: Path) -> int | None:
    """양도소득세·증여세 신고 파일의 분납할 세액. 0보다 크면 납부서가 납부기한별로 두 장이다. 읽지 못하면 None."""
    try:
        data = filing.read_bytes()
        gift = _records(data, "G101500")
        if gift:
            return _number(gift[0], _GIFT_INSTALLMENT)
        total = _transfer_total(data)
        return _number(total, _INSTALLMENT) if total is not None else None
    except Exception:
        return None


def file_amounts(tax: str, filing: Path) -> dict[str, int] | None:
    """{'tax_base', 'computed_tax', 'surcharge'}. 읽지 못하면 None."""
    try:
        data = filing.read_bytes()
        if tax == "양도소득세":
            _, _, _, base, computed = _TRANSFER
            total = _transfer_total(data)
            if total is None:
                return None
            return {"tax_base": _number(total, base), "computed_tax": _number(total, computed), "surcharge": 0}
        form, base, computed, surcharge = _SLICES[tax]
        for record in _records(data, form):
            return {"tax_base": _number(record, base), "computed_tax": _number(record, computed),
                    "surcharge": _number(record, surcharge)}
    except Exception:
        return None
    return None
