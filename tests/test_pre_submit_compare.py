"""제출 단추를 누르기 직전에 신고 파일과 홈택스 제출 목록의 성명·과세표준을 견준다(2026-12-23 사용자 승인).

모든 세목에서 성명·과세표준·주민등록번호 앞자리·신고서종류가 다르면 「제출 대기」로 가지 않고 멈춘다(2026-12-24, 다른
건의 제출 목록 앞에서 성공으로 끝난 사고 뒤). 화면에서 성명을 못 읽었으면 「같음」으로 보이지 않는다.
가상 자료만 쓴다(홈택스 접속 없음).
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from fake_hometax import filing as made_filing
from hometax import checkpoint, conversion
from hometax.conversion import Pending, check_file, compare_with_file

FIXTURES = Path(__file__).parent / "fixtures" / "yangdoseoksa"
EXPECTED = json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))["one_house_high"]
TRANSFER = FIXTURES / "one_house_high.01"


def transfer_row(name: str | None = None, tax_base: int | None = None) -> Pending:
    return Pending(EXPECTED["name"] if name is None else name, "2026년1월", "양도소득세 예정신고", "미제출",
                   EXPECTED["tax_base"] if tax_base is None else tax_base, 1000)


def gift_file(folder: Path, name: str = "가상수증", tax_base: int = 10_000_000) -> Path:
    """증여세 신고 파일 모양: 01 서식코드, 02 수증자 성명(23~52바이트), 03 과세표준(179~191바이트)."""
    head = b"01G101500" + b"0" * 60
    person = b"02G101500" + b"0" * 13 + name.encode("cp949").ljust(30)
    amount = bytearray(b"03G101500" + b"0" * 541)
    amount[178:191] = str(tax_base).rjust(13, "0").encode("ascii")
    filing = folder / "증여.01"
    filing.write_bytes(b"\r\n".join([head, person, bytes(amount)]) + b"\r\n")
    return filing


def test_same_name_and_tax_base_are_shown_as_same():
    lines, stop = compare_with_file("양도소득세", TRANSFER, transfer_row())
    assert stop == ""
    assert len(lines) == 2
    assert "성명" in lines[0] and lines[0].endswith("같음")
    assert "과세표준" in lines[1] and lines[1].endswith("같음")
    assert EXPECTED["name"] in lines[0] and f"{EXPECTED['tax_base']:,}" in lines[1]


def test_spaces_in_the_screen_name_do_not_count_as_a_difference():
    spaced = " ".join(EXPECTED["name"])
    lines, stop = compare_with_file("양도소득세", TRANSFER, transfer_row(name=f" {spaced} "))
    assert stop == "" and lines[0].endswith("같음")


def test_transfer_with_another_persons_name_stops():
    lines, stop = compare_with_file("양도소득세", TRANSFER, transfer_row(name="가상타인"))
    assert "다름" in lines[0] and "같음" not in lines[0]
    assert "가상타인" in stop and EXPECTED["name"] in stop
    assert "제출" in stop


def test_gift_with_another_name_stops(tmp_path):
    filing = gift_file(tmp_path)
    lines, stop = compare_with_file("증여세", filing, Pending("가상타인", "2026년7월", "증여세", "미제출", 10_000_000, 0))
    assert "성명" in stop and "가상타인" in stop
    assert "다름" in lines[0] and "가상수증" in lines[0] and "가상타인" in lines[0]
    assert lines[1].endswith("같음")


def test_inheritance_without_a_readable_name_stops_and_is_never_shown_as_same(tmp_path):
    filing = tmp_path / "상속.01"
    amount = bytearray(b"03G101000" + b"0" * 691)
    amount[51:65] = str(500_000_000).rjust(14, "0").encode("ascii")
    filing.write_bytes(b"01G101000" + b"0" * 60 + b"\r\n" + bytes(amount) + b"\r\n")
    lines, stop = compare_with_file("상속세", filing, Pending("가상상속", "2026년2월", "상속세", "미제출", 500_000_000, 0))
    assert "확인하지 못했습니다" in stop
    assert "확인 못 함" in lines[0] and "같음" not in lines[0]
    assert lines[1].endswith("같음")


@pytest.mark.parametrize("screen", ["", "   ", "-"])
def test_unreadable_screen_name_is_not_shown_as_same_and_needs_another_proof(screen):
    row = transfer_row(name=screen)
    lines, stop = compare_with_file("양도소득세", TRANSFER, row)
    assert "확인하지 못했습니다" in stop
    assert "확인 못 함" in lines[0] and "같음" not in lines[0]
    row.id_front = EXPECTED["rrn"][:6]  # 주민등록번호 앞자리와 과세표준이 맞으면 이어 간다(표시는 그대로 확인 못 함)
    lines, stop = compare_with_file("양도소득세", TRANSFER, row)
    assert stop == "" and "확인 못 함" in lines[0]


def test_masked_screen_name_is_unknown_when_visible_letters_agree_and_different_when_they_do_not():
    name = EXPECTED["name"]
    masked = name[0] + "*" * (len(name) - 2) + name[-1]
    lines, stop = compare_with_file("양도소득세", TRANSFER, transfer_row(name=masked))
    assert stop == "" and "확인 못 함" in lines[0] and "같음" not in lines[0]
    other = "갸" + "*" * (len(name) - 2) + name[-1]
    lines, stop = compare_with_file("양도소득세", TRANSFER, transfer_row(name=other))
    assert stop and "다름" in lines[0]


def test_tax_base_difference_stops():
    lines, stop = compare_with_file("양도소득세", TRANSFER, transfer_row(tax_base=1))
    assert "과세표준" in stop and "성명" not in stop
    assert lines[0].endswith("같음")
    assert "다름" in lines[1] and f"{EXPECTED['tax_base']:,}" in lines[1] and "같음" not in lines[1]


def test_tax_base_that_cannot_be_read_from_the_file_is_not_shown_as_same(tmp_path):
    filing = tmp_path / "빈.01"
    filing.write_bytes(b"01C116300")
    lines, stop = compare_with_file("양도소득세", filing, transfer_row())
    assert "확인하지 못했습니다" in stop  # 성명도 과세표준도 읽지 못했다
    assert all("같음" not in line for line in lines)
    assert all("확인 못 함" in line for line in lines)


def test_inheritance_form_code_is_checked(tmp_path):
    gift = tmp_path / "증여.01"
    gift.write_bytes(b"01G101500" + b"0" * 20)
    with pytest.raises(RuntimeError, match="상속세 신고 파일이 아닙니다"):
        check_file("상속세", gift)
    estate = tmp_path / "상속.01"
    estate.write_bytes(b"01G101000" + b"0" * 20)
    check_file("상속세", estate)


# ---- 「제출 대기」 흐름: 대조 줄이 「STEP 제출 대기」 앞에 나오고, 성명이 다르면 그 앞에서 멈춘다 ----

class Page:
    def __init__(self):
        self.marker = ""
        self.moved = []

    def evaluate(self, script, value=None):
        if value is not None:
            self.marker = value
        return self.marker

    def goto(self, url):
        self.moved.append(url)


@contextmanager
def _null():
    yield None


def waiting(tmp_path, monkeypatch, row: Pending):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    filing = tmp_path / "양도.01"
    filing.write_bytes(TRANSFER.read_bytes())
    page = Page()
    checkpoint.remember({}, checkpoint.digest(filing), row, page)

    @contextmanager
    def browser():
        yield page

    monkeypatch.setattr(checkpoint, "locked", _null)  # 잠금(msvcrt)은 다른 시험이 본다. 리눅스 CI에서도 돌게
    monkeypatch.setattr(conversion, "hometax_page", browser)
    monkeypatch.setattr(conversion, "_pending_rows", lambda page: [row])
    monkeypatch.setattr(conversion.popups, "visible_messages", lambda page: [])
    monkeypatch.setattr(conversion.login_module, "_cert_password", lambda page: None)
    monkeypatch.setattr(conversion, "_visible", lambda page, text: False)
    return filing, page


def test_wait_shows_the_comparison_right_before_the_submit_wait_step(tmp_path, monkeypatch, capsys):
    name = EXPECTED["name"]
    filing, page = waiting(tmp_path, monkeypatch, transfer_row(name=name[0] + "*" * (len(name) - 1)))
    with pytest.raises(TimeoutError):  # 아무도 누르지 않아 시간 초과(이 시험은 출력 순서만 본다)
        conversion.wait_for_user_submit(filing, tmp_path, timeout=0, poll=0)
    lines = capsys.readouterr().out.splitlines()
    step = next(i for i, line in enumerate(lines) if line.startswith("STEP 제출 대기"))
    shown = [line for line in lines[:step] if line.startswith(conversion.COMPARE_PREFIX)]
    assert len(shown) == 2 and shown == lines[step - 2:step]  # 바로 앞 두 줄
    assert "확인 못 함" in shown[0] and shown[1].endswith("같음")
    assert lines[step - 3] == conversion.COMPARE_STEP
    assert "STEP 제출" not in conversion.COMPARE_STEP  # 화면이 그 문구로 제출 뒤 취소를 경고한다(hometax/AGENTS.md)


def test_wait_stops_before_the_submit_wait_step_when_the_transfer_name_differs(tmp_path, monkeypatch, capsys):
    filing, page = waiting(tmp_path, monkeypatch, transfer_row(name="가상타인"))
    with pytest.raises(RuntimeError, match="가상타인"):
        conversion.wait_for_user_submit(filing, tmp_path, timeout=60, poll=0)
    out = capsys.readouterr().out
    assert "STEP 제출" not in out  # 제출 대기로 가지 않았다
    assert "다름" in out
    assert checkpoint.digest(filing) not in checkpoint.read().get("history", {})  # 제출 단계 이력을 남기지 않는다
    assert page.moved == [conversion.MAIN_URL]  # 다른 사람의 제출 목록을 화면에 남겨 두지 않는다


def test_wetax_configuration_carries_the_filing_owner_for_the_comparison(tmp_path):
    from wetax.conversion import configuration

    config = configuration("run", FIXTURES / "one_house_high.Y13", root=tmp_path)
    assert config["owner"] == EXPECTED["y13_name"]


# ---- 성명 표기: 전각·반각, 영문 대소문자는 같은 것으로 보고, ○·＊도 가림표로 본다(2026-12-23 PR 13 검토) ----

@pytest.mark.parametrize("file_name,screen,verdict", [
    ("KIM GASANG", "kim gasang", "같음"),
    ("Kim", "ＫＩＭ", "같음"),          # 전각 영문
    ("가상갑", "가상갑　", "같음"),       # 전각 공백
    ("가상갑", "가○갑", "확인 못 함"),
    ("가상갑", "가＊갑", "확인 못 함"),   # 전각 별표
    ("가상갑", "가*갑", "확인 못 함"),
    ("가상갑", "나○갑", "다름"),
    ("가상갑", "나＊갑", "다름"),
    ("가상갑", "가상갑 외 1명", "다름"),  # 덧붙은 글자는 지금처럼 다름
    ("가상갑", "가상을", "다름"),
])
def test_name_spelling_variants(file_name, screen, verdict):
    assert conversion._name_verdict(file_name, screen)[0] == verdict


# ---- 세목마다: 정상 신고는 막지 않고, 다른 건은 멈춘다(2026-12-24) ----

def listed(name="가상갑", base=10_000_000, form="", front="900101", status="미제출(2종)") -> Pending:
    return Pending(name, "2026년1월", form, status, base, 0, id_front=front)


@pytest.mark.parametrize("tax, form", [("양도소득세", "양도소득세 예정신고서"), ("증여세", "증여세 기본세율 신고서"),
                                       ("상속세", "상속세 신고서")])
def test_every_tax_passes_its_own_row_and_stops_on_another(tmp_path, tax, form):
    filing = made_filing(tmp_path, tax)
    lines, stop = compare_with_file(tax, filing, listed(form=form))
    assert stop == "" and all(line.endswith("같음") for line in lines)
    for what, other in (("성명", listed("가상을", form=form)), ("과세표준", listed(base=1, form=form)),
                        ("주민등록번호 앞자리", listed(form=form, front="700101")),
                        ("신고서종류", listed(form="증여세 신고서" if tax != "증여세" else "상속세 신고서"))):
        lines, stop = compare_with_file(tax, filing, other)
        assert what in stop and "다름" in "".join(lines)
        assert "900101" not in "".join(lines) + stop and "700101" not in "".join(lines) + stop


def test_inheritance_accepts_the_filer_or_the_deceased(tmp_path):
    filing = made_filing(tmp_path, "상속세")  # 피상속인 가상갑(900101), 신고인 가상상속(800202)
    assert compare_with_file("상속세", filing, listed("가상상속", front="800202"))[1] == ""
    lines, stop = compare_with_file("상속세", filing, listed("가상상속 외 2명", front="800202"))
    assert stop == "" and "확인 못 함" in lines[0]
    assert compare_with_file("상속세", filing, listed("가상상속 외 2명", base=1, front="800202"))[1]


def test_masked_name_needs_the_same_tax_base(tmp_path):
    filing = made_filing(tmp_path, "증여세")
    assert compare_with_file("증여세", filing, listed("가*갑"))[1] == ""
    assert compare_with_file("증여세", filing, listed("가*갑", base=1))[1]
    assert compare_with_file("증여세", filing, listed("***", front=""))[1]  # 보이는 글자가 하나도 없다
    assert compare_with_file("증여세", filing, listed("***"))[1] == ""  # 주민등록번호 앞자리와 과세표준이 맞다


def test_values_that_may_differ_by_themselves_are_not_a_stop(tmp_path):
    loss = made_filing(tmp_path, "양도소득세", tax_base=-5_000, file_name="차손.01")
    lines, stop = compare_with_file("양도소득세", loss, listed(base=0))
    assert stop == "" and "확인 못 함" in lines[1]
    long = made_filing(tmp_path, "양도소득세", "GASANG GABDOL VERY LONG NAMEXY", file_name="긴이름.01")
    lines, stop = compare_with_file("양도소득세", long, listed("GASANG GABDOL VERY LONG NAMEXYZ"))
    assert stop == "" and "확인 못 함" in lines[0]


@pytest.mark.parametrize("rows, listed_count", [(2, 2), (1, 3)])
def test_wait_stops_when_another_filing_shares_the_list(tmp_path, monkeypatch, capsys, rows, listed_count):
    row = transfer_row()
    row.listed = listed_count
    filing, page = waiting(tmp_path, monkeypatch, row)
    monkeypatch.setattr(conversion, "_pending_rows", lambda page: [row, transfer_row(name="가상타인")][:rows])
    with pytest.raises(RuntimeError, match="다른 신고가 함께"):
        conversion.wait_for_user_submit(filing, tmp_path, timeout=60, poll=0)
    assert "STEP 제출" not in capsys.readouterr().out and page.moved == [conversion.MAIN_URL]
    assert not checkpoint.read().get("history")
