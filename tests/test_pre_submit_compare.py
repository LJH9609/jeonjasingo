"""제출 단추를 누르기 직전에 신고 파일과 홈택스 제출 목록의 성명·과세표준을 견준다(2026-12-23 사용자 승인).

모든 세목에서 성명·과세표준·주민등록번호 앞자리·신고유형·과세년월·신고서종류가 다르면 「제출 대기」로 가지 않고 멈춘다(2026-12-24, 다른
건의 제출 목록 앞에서 성공으로 끝난 사고 뒤). 화면에서 성명을 못 읽었으면 「같음」으로 보이지 않는다.
가상 자료만 쓴다(홈택스 접속 없음).
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import replace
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
                   EXPECTED["tax_base"] if tax_base is None else tax_base, 1000,
                   kind="예정(중간예납)", filing_type="정기신고", id_front=EXPECTED["rrn"][:6])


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
    row.id_front = ""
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

    def on(self, event, handler):
        pass

    remove_listener = on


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
    monkeypatch.setattr(conversion, "LIST_STEP", 0)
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
    assert (config["payable"], config["year"]) == (794_350, "2026")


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

ESTATE, TRANSFER_FORM = "상속세 신고서", "양도소득세 예정신고서"


def listed(name="가상갑", base=10_000_000, form="증여세 신고서", front="900101", status="미제출(2종)",
           period="2026년1월", filing_type="정기신고") -> Pending:
    return Pending(name, period, form, status, base, 0, kind="예정(중간예납)", filing_type=filing_type, id_front=front)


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
    assert compare_with_file("상속세", filing, listed("가상상속", form=ESTATE, front="800202"))[1] == ""
    lines, stop = compare_with_file("상속세", filing, listed("가상상속 외 2명", form=ESTATE, front="800202"))
    assert stop == "" and "확인 못 함" in lines[0]
    assert compare_with_file("상속세", filing, listed("가상상속 외 2명", base=1, form=ESTATE, front="800202"))[1]
    # 신고인 성명에 피상속인 앞자리를 섞어 맞다고 하지 않는다
    assert "앞자리" in compare_with_file("상속세", filing, listed("가상상속", form=ESTATE, front="900101"))[1]


def test_masked_name_needs_the_same_tax_base(tmp_path):
    filing = made_filing(tmp_path, "증여세")
    assert compare_with_file("증여세", filing, listed("가*갑"))[1] == ""
    assert compare_with_file("증여세", filing, listed("가*갑", base=1))[1]
    assert compare_with_file("증여세", filing, listed("***", front=""))[1]  # 보이는 글자가 하나도 없다
    assert compare_with_file("증여세", filing, listed("***"))[1] == ""  # 주민등록번호 앞자리와 과세표준이 맞다


def test_values_that_may_differ_by_themselves_are_not_a_stop(tmp_path):
    loss = made_filing(tmp_path, "양도소득세", tax_base=-5_000, file_name="차손.01")
    lines, stop = compare_with_file("양도소득세", loss, listed(base=0, form=TRANSFER_FORM))
    assert stop == "" and "확인 못 함" in lines[1]
    long = made_filing(tmp_path, "양도소득세", "GASANG GABDOL VERY LONG NAMEXY", file_name="긴이름.01")
    lines, stop = compare_with_file("양도소득세", long, listed("GASANG GABDOL VERY LONG NAMEXYZ", form=TRANSFER_FORM))
    assert stop == "" and "확인 못 함" in lines[0]


@pytest.mark.parametrize("change, what", [
    ({"filing_type": "수정신고"}, "신고유형"), ({"filing_type": "기한후신고"}, "신고유형"), ({"filing_type": ""}, "신고유형"),
    ({"period": "2025년12월"}, "과세년월"), ({"period": "-"}, "과세년월"),
    ({"form": "양도소득세 확정신고서", "kind": "확정"}, "예정·확정"), ({"form": "", "kind": ""}, "신고서종류"),
])
def test_another_filing_of_the_same_person_stops(tmp_path, change, what):
    """성명·주민등록번호 앞자리·과세표준(0원)이 모두 같아도 신고유형·과세년월·예정확정이 다르거나 안 읽히면 멈춘다."""
    filing = made_filing(tmp_path, "양도소득세", tax_base=0)
    row = listed(base=0, form=TRANSFER_FORM)
    assert compare_with_file("양도소득세", filing, row)[1] == ""
    lines, stop = compare_with_file("양도소득세", filing, replace(row, **change))
    assert what in stop and any(what in line and not line.endswith("같음") for line in lines)


@pytest.mark.parametrize("tax", ["양도소득세", "증여세", "상속세"])
@pytest.mark.parametrize("detail, filing_type", [("01", "정기신고"), ("02", "수정신고"), ("03", "기한후신고")])
def test_every_filing_type_passes_its_own_row(tmp_path, tax, detail, filing_type):
    filing = made_filing(tmp_path, tax, detail=detail, period="202512", tax_base=0)
    form = {"양도소득세": TRANSFER_FORM, "상속세": ESTATE}.get(tax, "증여세 신고서")
    row = listed(base=0, form=form, period="2025년12월", filing_type=filing_type)
    assert compare_with_file(tax, filing, row)[1] == ""


@pytest.mark.parametrize("name", ["가**", "***", ""])
def test_without_a_whole_name_or_id_front_the_person_is_unknown(tmp_path, name):
    filing = made_filing(tmp_path, "증여세", tax_base=0)
    assert "누구의 신고인지" in compare_with_file("증여세", filing, listed(name, base=0, front=""))[1]
    assert compare_with_file("증여세", filing, listed(name, base=0))[1] == ""  # 앞자리가 맞으면 이어 간다


def test_policy_can_show_only_but_never_without_a_person_or_a_matching_filing(tmp_path, monkeypatch):
    filing = made_filing(tmp_path, "증여세")
    assert all(choice == conversion.STOP for tax in conversion.MISMATCH_POLICY.values() for choice in tax.values())
    monkeypatch.setitem(conversion.MISMATCH_POLICY, "증여세", {"성명": conversion.SHOW, "과세표준": conversion.SHOW})
    lines, stop = compare_with_file("증여세", filing, listed("가상을", base=1))  # 앞자리는 맞다
    assert stop == "" and "다름" in lines[0] and "다름" in lines[1]  # 멈추지 않아도 다름은 보인다
    assert "누구의 신고인지" in compare_with_file("증여세", filing, listed("가상을", front=""))[1]
    assert "앞자리" in compare_with_file("증여세", filing, listed(front="700101"))[1]
    assert "신고유형" in compare_with_file("증여세", filing, listed(filing_type="수정신고"))[1]


def test_saved_pair_is_bound_to_every_compared_value_and_keeps_no_trace_of_the_id_front():
    """앞자리는 지문으로도 저장하지 않는다. 바뀐 앞자리는 제출 단계가 신고 파일을 다시 읽어 막는다(아래 시험)."""
    row, page = listed(), Page()
    state: dict = {}
    page.marker = "m"
    state["active"] = {"sha256": "s", "row": checkpoint.key(row), "marker": "m"}
    checkpoint.assert_current(state, "s", row, page)
    assert not [name for name in state["active"]["row"] if "front" in name]
    for change in ({"filing_type": "수정신고"}, {"period": "2025년12월"}, {"form": "x"}, {"kind": "확정"},
                   {"name": "가상을"}, {"tax_base": 1}):
        with pytest.raises(RuntimeError):
            checkpoint.assert_current(state, "s", replace(row, **change), page)


@pytest.mark.parametrize("change, why", [({"id_front": "700101"}, "앞자리"), ({"name": "가상타인"}, "검증 기록"),
                                         ({"status": "제출"}, "미제출 신고가 아닙니다")])
def test_list_that_became_another_single_filing_stops_and_leaves_the_screen(tmp_path, monkeypatch, change, why):
    """검증 뒤 목록이 다른 1건으로 바뀌었다. 멈추고, 그 목록을 화면에 남겨 두지 않는다."""
    row = transfer_row()
    filing, page = waiting(tmp_path, monkeypatch, row)
    monkeypatch.setattr(conversion, "_pending_rows", lambda page: [replace(row, **change)])
    with pytest.raises(RuntimeError, match=why):
        conversion.wait_for_user_submit(filing, tmp_path, timeout=60, poll=0)
    assert page.moved == [conversion.MAIN_URL] and not checkpoint.read().get("history")


@pytest.mark.parametrize("rows, listed_count", [(2, 2), (1, 3)])
def test_wait_stops_when_another_filing_shares_the_list(tmp_path, monkeypatch, capsys, rows, listed_count):
    row = transfer_row()
    row.listed = listed_count
    monkeypatch.setattr(conversion, "LIST_WAIT", 0.05)
    monkeypatch.setattr(conversion, "LIST_STEP", 0)
    filing, page = waiting(tmp_path, monkeypatch, row)
    monkeypatch.setattr(conversion, "_pending_rows", lambda page: [row, replace(row, name="가상타인")][:rows])
    with pytest.raises(RuntimeError, match="다른 신고가 함께"):
        conversion.wait_for_user_submit(filing, tmp_path, timeout=60, poll=0)
    assert "STEP 제출" not in capsys.readouterr().out and page.moved == [conversion.MAIN_URL]
    assert not checkpoint.read().get("history")
