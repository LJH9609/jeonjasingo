import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hometax import clients as c, login

HEAD = ["순번", "상호", "사업자등록번호", "기타", "업종코드", "종목"]
ONE = ["1", "가상상점", "000-00-00001", "제외할 값", "001234", "예시"]
TWO = ["2", "가상개인", "", "", "", ""]
REQUEST = {"scope": "bookkeeping", "operation": "clients"}
BUSINESS = dict(REQUEST, operation="client_business", number="0000000001")


def test_only_allowed_fields_and_exact_selection(monkeypatch):
    rows = c._parse("총 2건", HEAD, [ONE, TWO])
    monkeypatch.setattr(c, "_current", lambda scope: rows)
    assert c.lookup(REQUEST)["result"] == rows
    assert c.lookup(BUSINESS)["result"] == {
        "name": "가상상점",
        "number": "0000000001",
        "industry_code": "001234",
        "item": "예시",
    }
    assert c.lookup(dict(BUSINESS, number="000-00-00002"))["status"] == "not_in_view"
    assert c.lookup(dict(REQUEST, scope="filing"))["source"] == c.TITLES["filing"]


def test_empty_requires_evidence(monkeypatch):
    rows = c._parse("총 0 건", HEAD, [["조회된 자료가 없습니다."]])
    monkeypatch.setattr(c, "_current", lambda scope: rows)
    assert c.lookup(REQUEST)["status"] == "empty"
    assert c.lookup(BUSINESS)["status"] == "not_in_view"


@pytest.mark.parametrize(
    "total,headers,rows",
    [
        ("총 0건", HEAD, []),
        ("총 0건", HEAD, [["조회 실패"]]),
        ("총 1건", HEAD, [["조회 결과가 없습니다."]]),
        ("총 1,000건", HEAD, [ONE, TWO]),
        ("총 1건", HEAD, [TWO]),
        ("총 2건", HEAD, [ONE, ONE]),
        ("총 2건", HEAD, [ONE, ["2", *ONE[1:]]]),
        ("총 1건", HEAD, [ONE[:-1]]),
        ("총 1건", HEAD + ["상호"], [ONE + ["다른 상호"]]),
        ("총 1건", HEAD[1:], [ONE[1:]]),
        ("총 1건", HEAD, [["1", "가상", "***-**-*****", *ONE[3:]]]),
        ("총 1건", HEAD, [["1", "000000-0000000", *ONE[2:]]]),
        ("총 1건", HEAD, [[*ONE[:4], "123", ""]]),
        ("전체 1건", HEAD, [ONE]),
    ],
)
def test_incomplete_or_ambiguous(total, headers, rows):
    with pytest.raises(c.Unverified):
        c._parse(total, headers, rows)


@pytest.mark.parametrize(
    "request_data",
    [
        {},
        [],
        dict(REQUEST, scope="등록"),
        dict(BUSINESS, number="123"),
        dict(BUSINESS, number=1),
        dict(REQUEST, password="입력 금지"),
    ],
)
def test_invalid_never_connects(request_data, monkeypatch):
    connect = Mock()
    monkeypatch.setattr(c, "_current", connect)
    assert c.lookup(request_data) == {"status": "invalid_input"}
    connect.assert_not_called()


def test_failure_does_not_echo(monkeypatch, capsys):
    monkeypatch.setattr(c, "_current", Mock(side_effect=RuntimeError(ONE[1])))
    assert c.lookup(BUSINESS) == {"status": "unverified"}
    assert capsys.readouterr() == ("", "")


def test_read_only_current_table(monkeypatch):
    page = Mock(url="https://www.hometax.go.kr/")
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])
    monkeypatch.setattr(login, "wait_header", Mock(return_value="in"))
    page.locator.return_value.count.return_value = 0
    main = page.get_by_role.return_value
    main.count.return_value = 1
    heading = main.get_by_role.return_value
    heading.count.return_value = 1
    total = main.get_by_text.return_value.filter.return_value
    total.count.return_value = 1
    total.inner_text.return_value = "총 1건"
    table = main.locator.return_value
    table.count.return_value = 1
    contents = table.locator.return_value
    contents.all_inner_texts.return_value = HEAD
    contents.evaluate_all.return_value = [ONE]
    assert c._read(browser, "filing")[0]["name"] == ONE[1]
    main.get_by_role.assert_called_with("heading", name=c.TITLES["filing"], exact=True)
    assert contents.evaluate_all.call_args.args[1]["selected"] == [0, 1, 2, 5, 4]
    heading.count.return_value = 0
    with pytest.raises(c.Unverified):
        c._read(browser, "filing")
    page.goto.assert_not_called()
    page.click.assert_not_called()


def test_unstable_or_wrong_page(monkeypatch):
    page = SimpleNamespace(url="https://hometax.go.kr.example.org/")
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])
    header = Mock(return_value="in")
    monkeypatch.setattr(login, "wait_header", header)
    snapshot = Mock(side_effect=[[ONE], [TWO]])
    monkeypatch.setattr(c, "_snapshot", snapshot)
    with pytest.raises(c.Unverified):
        c._read(browser, "filing")
    header.assert_not_called()
    page.url = "https://hometax.go.kr/"
    with pytest.raises(c.Unverified):
        c._read(browser, "filing")
    assert snapshot.call_count == 2
    header.return_value = "out"
    with pytest.raises(c.Unverified):
        c._read(browser, "filing")
    assert snapshot.call_count == 2


def test_cli_pipe_and_file(tmp_path):
    cmd = [sys.executable, "-m", "hometax.clients"]
    result = subprocess.run(cmd, input=b"{}", capture_output=True)
    assert result.returncode == 1 and not result.stderr
    assert json.loads(result.stdout) == {"status": "invalid_input"}
    path = tmp_path / "blocked"
    with path.open("wb") as output:
        result = subprocess.run(cmd, input=b"{}", stdout=output)
    assert result.returncode == 1 and not path.read_bytes()
