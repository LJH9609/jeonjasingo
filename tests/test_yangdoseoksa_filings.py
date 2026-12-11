"""양도석사가 만든 신고 파일을 전자신고가 바로 읽는지 대조한다(홈택스·위택스 접속 없음).

견본(tests/fixtures/yangdoseoksa)은 양도석사가 가상 사건으로 만든 .01·.Y13과, 양도석사가 계산한 값(expected.json)이다.
만드는 법은 그 폴더의 make_samples.py에 있다. 전자신고는 신고 파일을 고정 바이트 자리(CP949)로 읽는다
(hometax/amounts.py·batch.py·attach.py·conversion.py, wetax/filing.py). 자리는 국세청 양도소득세 전자신고
파일설명서 V5.17의 01·03 레코드를 따른다: 01 납세자ID 10~22·신고구분코드 27~28·성명 72~101,
03 국내외분 10·세율구분 11~12·과세표준 52~64·산출세액 70~82·분납할 세액 200~212.
한글 성명이 든 줄에서도 자리가 밀리지 않는지(바이트 기준) 같이 본다.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hometax.amounts import file_amounts, installment
from hometax.attach import taxpayer_id
from hometax.batch import classify, taxpayer_name
from hometax.conversion import check_file, transfer_kind
from wetax.filing import check_file as check_y13

FIXTURES = Path(__file__).parent / "fixtures" / "yangdoseoksa"
EXPECTED = json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))


def test_fixture_set_covers_the_shapes_we_rely_on():
    """1세대1주택 고가·감면·자산 2건 묶음·양수인 2명·분납·확정신고, Y13 2건."""
    assert set(EXPECTED) == {"one_house_high", "relief77", "two_assets_same_day", "two_buyers_building",
                             "installment", "final_2025"}
    assert any(e["installment"] > 0 for e in EXPECTED.values())
    assert sorted(p.stem for p in FIXTURES.glob("*.Y13")) == ["one_house_high", "relief77"]


@pytest.mark.parametrize("key", sorted(EXPECTED))
def test_hometax_reader_matches_yangdoseoksa(key):
    e = EXPECTED[key]
    filing = FIXTURES / f"{key}.01"
    check_file("양도소득세", filing)  # 서식코드 C1163
    assert classify(filing).tax == "양도소득세"
    assert file_amounts("양도소득세", filing) == {
        "tax_base": e["tax_base"], "computed_tax": e["computed_tax"], "surcharge": 0}
    assert installment(filing) == e["installment"]
    assert taxpayer_name(filing) == e["name"]
    assert taxpayer_id(filing) == e["rrn"]
    assert transfer_kind(filing) == e["kind"] + "신고"
    if e["calc_tax_base"] is not None:  # 양도석사 계산 화면 값과도 같다(묶음·확정은 계산 단계가 달라 파일 값만 본다)
        assert (e["tax_base"], e["computed_tax"]) == (e["calc_tax_base"], e["calc_computed_tax"])


@pytest.mark.parametrize("key", sorted(p.stem for p in FIXTURES.glob("*.Y13")))
def test_wetax_reader_accepts_yangdoseoksa_y13(key):
    y13 = FIXTURES / f"{key}.Y13"
    check_y13(y13)  # 레코드 길이 161·962·250, 단일 납세자
    assert classify(y13).tax == "지방소득세"
    assert taxpayer_name(y13) == EXPECTED[key]["y13_name"]
    # 일괄 신고 창은 .Y13과 .01의 신고인 성명이 같아야 한 칸으로 받는다
    assert taxpayer_name(y13) == taxpayer_name(FIXTURES / f"{key}.01")


@pytest.mark.parametrize("key", sorted(EXPECTED))
def test_korean_name_does_not_shift_byte_positions(key):
    """성명은 CP949 바이트로 30칸이다. 한글 한 글자가 2바이트라도 줄 길이와 뒤 칸의 시작 자리가 그대로인지 본다."""
    data = (FIXTURES / f"{key}.01").read_bytes()
    lines = data.split(b"\r\n")
    head = next(line for line in lines if line[:2] == b"01")
    name = head[71:101]
    assert name.decode("cp949").strip() == EXPECTED[key]["name"]
    assert len(name.rstrip(b" ")) == len(EXPECTED[key]["name"].encode("cp949"))
    assert len({len(line) for line in lines if line[:9] == b"03C116300"}) == 1  # 03 줄은 모두 같은 바이트 길이
