"""외부 접속 없이 가상 기준 목록과 수집 결과만 대조한다."""

from dataclasses import replace
from datetime import date, datetime

import pytest

from hometax.bookkeeping import Batch, Entry, Scope, verify

START, END = date(2024, 2, 1), date(2024, 2, 29)
REQUEST = Scope("TEST-A", START, END)


def entry(source="카드", side="매입", doc="D1", trade="T1", amount=100, day=START):
    return Entry("TEST-A", day, source, side, doc, trade, "SHOP", amount, "정상")


def collect(*rows):
    return tuple(
        Batch(REQUEST, source, side, tuple(
            row for row in rows if (row.source, row.side) == (source, side)
        ))
        for source in ("전자세금계산서", "계산서", "카드", "현금영수증")
        for side in ("매입", "매출")
    )


def held(expected, received, reason):
    result = verify(REQUEST, expected, received)
    assert result.totals is None
    assert any(reason in issue for issue in result.issues), result.issues
    assert "TEST-A" not in repr(result) and "SHOP" not in repr(result)
    return result.issues


def test_all_sources_both_sides_and_inclusive_boundaries_in_any_order():
    expected = collect(
        entry(), entry("전자세금계산서", "매출", "D1", "T2", 120, END),
        entry("계산서", "매입", "D1", "T3", 30),
        entry("현금영수증", "매출", "D1", "T4", 80),
    )
    received = collect(
        entry("현금영수증", "매출", "D1", "T4", 80),
        entry("계산서", "매입", "D1", "T3", 30),
        entry("전자세금계산서", "매출", "D1", "T2", 120, END), entry(),
    )[::-1]
    assert verify(REQUEST, expected, received).totals == {"매입": 130, "매출": 200}
    assert verify(REQUEST, collect(), collect()).totals == {"매입": 0, "매출": 0}


def test_empty_result_still_needs_every_group_once_and_the_exact_query():
    empty = collect()
    held(empty, empty[:-1], "현금영수증 매출 묶음 누락")
    held(empty[1:], empty, "기준 전자세금계산서 매입 묶음 누락")
    held(empty, empty[:-1] + empty[:1], "묶음 중복")
    for wrong in (replace(REQUEST, client="TEST-B"), replace(REQUEST, end=START)):
        held(empty, (replace(empty[0], scope=wrong),) + empty[1:], "고객 또는 기간")
    held(empty, (replace(empty[0], rows=None),) + empty[1:], "결과 미확인")
    assert verify(replace(REQUEST, start=END, end=START), empty, empty).totals is None


@pytest.mark.parametrize("changes, reason", [
    ({"client": "TEST-B"}, "고객"), ({"client": ""}, "고객"),
    ({"day": date(2024, 3, 1)}, "기간 밖"), ({"day": datetime(2024, 2, 1)}, "날짜"),
    ({"source": "계산서"}, "증빙 종류"),
    ({"side": "매출"}, "매입·매출"),
    ({"trade": ""}, "식별"), ({"partner": "S*"}, "식별"), ({"document": " D1"}, "식별"),
    ({"amount": True}, "금액"), ({"amount": 100.0}, "금액"), ({"amount": -10}, "금액"),
    ({"amount": 0}, "금액"), ({"state": ""}, "상태"), ({"original": "D0"}, "원거래"),
    ({"amount": 101}, "내용 불일치"), ({"day": END}, "내용 불일치"),
])
def test_row_is_checked_against_group_request_and_reference(changes, reason):
    batches = collect(entry())
    bad = replace(batches[4], rows=(replace(entry(), **changes),))
    held(batches, batches[:4] + (bad,) + batches[5:], reason)


@pytest.mark.parametrize("state", ["취소", "수정"])
@pytest.mark.parametrize("original", ["D1", "MISSING", None])
def test_neither_net_nor_replace_even_when_reference_agrees(state, original):
    changed = replace(entry(doc="D2", trade="T2", amount=20), state=state, original=original)
    issues = held(collect(entry(), changed), collect(changed, entry()), state)
    detail = "원거래 후보 수집 카드 매입 2행" if original == "D1" else "원거래 미확인"
    assert any(detail in issue for issue in issues)


def test_original_number_alone_cannot_link_another_source_or_side():
    changed = replace(entry(doc="D2"), state="취소", original="D1")
    duplicate = collect(entry(), entry(), changed)
    issues = held(duplicate, duplicate, "원거래 미확인")
    assert not any("원거래 후보" in issue for issue in issues)
    for other in (entry(source="계산서"), entry(side="매출"), replace(entry(), partner="ELSE")):
        issues = held(collect(other, changed), collect(changed, other), "원거래 미확인")
        assert not any("원거래 후보" in issue for issue in issues)


def test_equal_counts_and_equal_totals_can_hide_substitution_or_duplication():
    second = entry(doc="D2", trade="T2", day=END)
    expected = collect(entry(), second)
    issues = held(expected, collect(entry(), replace(second, document="D3")), "누락")
    assert any("기준에 없는" in issue for issue in issues)
    held(expected, collect(entry(), entry()), "증빙 번호 중복")
    held(collect(entry(), entry()), collect(entry()), "증빙 번호 중복")


def test_cross_source_references_and_coincidences_are_never_merged():
    other = entry("계산서", "매출", "D2", "T1", 200, END)
    held(collect(entry(), other), collect(other, entry()), "거래 번호 중복")
    similar = entry("현금영수증", "매입", "D2", "T2")
    held(collect(entry(), similar), collect(similar, entry()), "같은 날짜")
    separate = replace(similar, partner="OTHER")
    assert verify(REQUEST, collect(entry(), separate), collect(separate, entry())).totals == {
        "매입": 200, "매출": 0
    }
