from pathlib import Path

import pytest

from wetax.filing import check_file


def sample() -> bytes:
    return b"\r\n".join(prefix.ljust(size, b" ") for prefix, size in (
        (b"01C116300", 161), (b"02C116300", 962),
        (b"03C116300", 250), (b"03C116300", 250),
    )) + b"\r\n"


def test_reads_without_rewriting_and_detects_external_edit(tmp_path):
    path = tmp_path / "가상.Y13"
    raw = sample()
    path.write_bytes(raw)
    filing = check_file(path)
    assert filing.path == path.resolve() and filing.records == 4
    filing.verify_unchanged()
    assert path.read_bytes() == raw
    path.write_bytes(raw.replace(b" ", b"0", 1))
    with pytest.raises(ValueError, match="변경"):
        filing.verify_unchanged()


@pytest.mark.parametrize("name,raw", [
    ("국세.01", sample()), ("국세.Y13", sample().replace(b"02C116300", b"02G101500")),
    ("빈파일.Y13", b""), ("여러명.Y13", sample() + sample()),
    ("길이.Y13", sample().replace(b"01C116300", b"01C1163000")),
    ("인코딩.Y13", sample().replace(b" ", b"\xff", 1)),
])
def test_rejects_wrong_tax_truncation_multiple_taxpayers_and_encoding(tmp_path, name, raw):
    path = tmp_path / name
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        check_file(path)


def test_missing_file_does_not_create_file(tmp_path):
    path = tmp_path / "missing.Y13"
    with pytest.raises(FileNotFoundError):
        check_file(path)
    assert not Path(path).exists()


# ---- 위택스 신고 목록과 견줄 값(2026-12-24) ----

FIXTURES = Path(__file__).parent / "fixtures" / "yangdoseoksa"


def facts_file(path, *, name="가상갑", year="2026", payable="00000000001230", total=b"1", code=b"00"):
    second = bytearray(b"02C116300".ljust(962))
    second[22:102] = name.encode("cp949").ljust(80)
    second[529:533] = year.encode()
    rows = []
    for kind, rate, amount in ((b"2", b"10", "00000000009990"), (total, code, payable)):
        row = bytearray(b"03C116300".ljust(250))
        row[9:10], row[11:13], row[208:222] = kind, rate, amount.encode()
        rows.append(bytes(row))
    path.write_bytes(b"\r\n".join([b"01C116300".ljust(161), bytes(second), *rows]) + b"\r\n")
    return check_file(path)


@pytest.mark.parametrize("key, owner, payable", [
    ("one_house_high", "시험-S5", 794_350),  # 산출세액 794,352원에서 10원 미만 버림
    ("relief77", "시험-S4", 3_531_070),  # 산출세액 4,154,210원 - 감면세액 623,131원, 10원 미만 버림
])
def test_reads_the_values_to_compare_with_the_wetax_list(key, owner, payable):
    filing = check_file(FIXTURES / f"{key}.Y13")
    assert (filing.owner, filing.year, filing.payable) == (owner, "2026", payable)
    assert owner not in repr(filing)


def test_uses_the_total_row_and_the_whole_name_field(tmp_path):
    long_name = "가상" * 18  # 72바이트. 홈택스 파일의 성명 칸(30바이트)보다 길다
    filing = facts_file(tmp_path / "가상.Y13", name=long_name)
    assert (filing.owner, filing.payable) == (long_name, 1230)
    assert facts_file(tmp_path / "환급.Y13", payable="-0000000001230").payable == -1230


@pytest.mark.parametrize("change, empty", [
    ({"name": ""}, "owner"), ({"year": "    "}, "year"), ({"payable": " " * 14}, "payable"),
    ({"total": b"2"}, "payable"), ({"code": b"10"}, "payable"),
])
def test_unreadable_values_stay_empty_instead_of_zero(tmp_path, change, empty):
    assert getattr(facts_file(tmp_path / "가상.Y13", **change), empty) in ("", None)
