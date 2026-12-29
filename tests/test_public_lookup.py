import hashlib
import json
import io
import sys

import openpyxl
import pytest

from hometax_public import industry, business_status
from hometax_public import industries
from hometax_public import __main__ as cli
from hometax_public.status import _parse


@pytest.fixture
def catalog(monkeypatch):
    book = openpyxl.Workbook()
    book.active.append(industries.HEADER)
    book.active.append(["2025", "011000", "농업", "농업", "곡물", "곡물 재배", "예시", 0, 0, 0])
    book.active.append(
        [
            "2025",
            "940906",
            "개인서비스업",
            "인적용역",
            "기타자영업",
            "보험설계사",
            "예시",
            77.6,
            68.6,
            28.5,
        ]
    )
    output = io.BytesIO()
    book.save(output)
    data = output.getvalue()
    monkeypatch.setattr(industries, "download", lambda: data)
    monkeypatch.setattr(industries, "DIGEST", hashlib.sha256(data).hexdigest())
    industries.catalog.cache_clear()
    yield
    industries.catalog.cache_clear()


def test_by_year_and_code(catalog):
    assert industry(2025, "011000").name == "곡물 재배"
    assert industry(2025, "940906").name == "보험설계사"
    assert industry(2025, "999999") is None
    with pytest.raises(ValueError):
        industry(2024, "940906")
    with pytest.raises(ValueError):
        industry(2025, "11000")


def test_changed_file_is_not_a_missing_code(catalog, monkeypatch):
    monkeypatch.setattr(industries, "download", lambda: b"error page")
    with pytest.raises(RuntimeError):
        industry(2025, "940906")


@pytest.mark.parametrize("number", ["", "123-45", "1234567890123", "123--4567890", "０" * 10])
def test_reject_invalid_number_before_browser(number):
    with pytest.raises(ValueError):
        business_status(number)


def test_status_preserves_reported_description_and_date():
    result = _parse("000-00-00000\t가상 상태\t2025-12-31", "000-00-00000")
    assert (result.description, result.as_of) == ("가상 상태", "2025-12-31")


@pytest.mark.parametrize(
    "row",
    [
        "000-00-00001\t가상 상태\t2025-12-31",
        "000-00-00000\t\t2025-12-31",
        "000-00-00000\t가상 상태\t2025-02-30",
        "000-00-00000\t가상 상태",
        "이용안내",
    ],
)
def test_incomplete_or_unrelated_status_is_unverified(row):
    with pytest.raises(RuntimeError):
        _parse(row, "000-00-00000")


def test_cli_does_not_expose_exception_or_input(monkeypatch, capsys):
    def failed(number):
        raise RuntimeError(number)

    monkeypatch.setattr(cli, "business_status", failed)
    request = b'{"operation":"business_status","number":"0000000000"}'
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(request)))
    assert cli.main() == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"status": "unverified"}
    assert output.err == ""


def test_cli_unknown_industry(catalog):
    assert cli.lookup({"operation": "industry", "year": 2025, "code": "999999"}) == {
        "status": "not_found"
    }
