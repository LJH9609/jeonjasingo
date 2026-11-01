"""스캔 나누기: 쪽 판정·사람 배정은 가상 신호로, OCR·쓰기는 글자를 그려 이미지로 구운 가상 PDF로 본다.

실제 고객 스캔은 쓰지 않는다. OCR 시험은 pymupdf·winrt·Windows 한국어 OCR·맑은 고딕이 있어야 돈다.
"""
import json
import re
from pathlib import Path

import pytest

from hometax import split

FONT = Path(r"C:\Windows\Fonts\malgun.ttf")
RRN = "900101-1234567"  # 가상 번호. 출력 어디에도 나오면 안 된다


def ocr_available() -> bool:
    try:
        import pymupdf  # noqa: F401
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
        return OcrEngine.is_language_supported(Language("ko"))
    except Exception:
        return False


needs_ocr = pytest.mark.skipif(not FONT.exists() or not ocr_available(), reason="pymupdf·Windows 한국어 OCR·맑은 고딕이 없다")


def transfer_filing(path: Path, name: str) -> Path:
    """01 레코드 72~101바이트에 성명(CP949)을 둔 가상 양도소득세 신고 파일."""
    path.write_bytes(b"01C116300" + RRN.replace("-", "").encode() + b" " * 49 + name.encode("cp949").ljust(30) + b"\r\n")
    return path


def gift_filing(path: Path, name: str) -> Path:
    """02 레코드 23~52바이트에 수증자 성명을 둔 가상 증여세 신고 파일(01 레코드 성명은 세무대리인)."""
    rrn = RRN.replace("-", "").encode()
    path.write_bytes(b"01G101500" + rrn + b" " * 36 + "대리인".encode("cp949").ljust(30) + b"\r\n"
                     + b"02G101500" + rrn + name.encode("cp949").ljust(30) + b"1165010100\r\n")
    return path


# ---------- 쪽 신호(가상 OCR 행) ----------

def info(**kw) -> dict:
    base = {"law": "", "form": "", "annex": False, "first": False, "cont": False, "name": "", "alias": "", "title": ""}
    base.update(kw)
    return base


def first(name: str, law: str = "소득세법", form: str = "제84호") -> dict:
    return info(law=law, form=form, first=True, cont=True, name=name, title="과세표준 신고 및 납부계산서")


def annex(alias: str = "") -> dict:
    return info(law="소득세법", form="제84호 부표1", annex=True, cont=True, alias=alias)


def test_plan_flags_pages_before_the_first_report_and_duplicate_reports():
    people, flags = split.plan([info(), first("가상일"), annex("가상일"), info(), first("가상일"), info()], ["가상일"])
    assert [(p["name"], p["report"], p["attach"]) for p in people] == [("가상일", [2, 3], [4]), ("가상일", [5], [6])]
    assert flags == ["1쪽: 첫 신고서보다 앞에 있어 누구의 쪽인지 모릅니다.",
                     "가상일: 신고서 첫 쪽이 2번 나옵니다(기신고 사본이 첨부에 섞였거나 같은 사람이 둘)."]


def test_plan_flags_alias_mismatch_missing_name_and_missing_attachments():
    pages = [first("가상일"), annex("가상이"), info(), first("")]
    people, flags = split.plan(pages, [])
    assert people[1]["name"] == "" and people[1]["attach"] == []
    assert "가상일: 부표의 양도인 이름 ['가상이']이 신고서 첫 쪽의 성명과 다릅니다." in flags
    assert "4쪽: 신고서 첫 쪽인데 성명을 읽지 못했습니다." in flags
    assert "?: 신고서 뒤에 첨부서류 쪽이 없습니다." in flags
    people, flags = split.plan(pages, ["가상일", "임시삼"])  # 빈 성명이 하나, 짝 없는 이름이 하나면 그 이름이다
    assert people[1]["name"] == "임시삼" and "성명 못 읽음 → 신고 파일 「임시삼」" in people[1]["evidence"]
    assert "임시삼: 신고서 뒤에 첨부서류 쪽이 없습니다." in flags and not any("찾지 못했습니다" in f for f in flags)
    _, flags = split.plan([first(""), info(), first(""), info()], ["가상일", "임시삼"])  # 둘 다 비면 채우지 않는다
    assert flags[:2] == ["1쪽: 신고서 첫 쪽인데 성명을 읽지 못했습니다.", "3쪽: 신고서 첫 쪽인데 성명을 읽지 못했습니다."]


def test_plan_trusts_the_annex_name_when_the_first_page_name_is_wrong_or_blank():
    # 저화질 스캔에서 「가상태」가 「가싱대」로 읽혔지만 부표1의 「(양도인 가상태)」가 맞았다(2026-10-29 실제 스캔 보정, 이름은 가상).
    people, flags = split.plan([first("가싱대"), annex("가상태"), info()], ["가상태"])
    assert people[0]["name"] == "가상태" and flags == []
    assert "성명 OCR 「가싱대」 → 부표 양도인 「가상태」" in people[0]["evidence"]
    people, flags = split.plan([first(""), annex("가상일"), info()], [])
    assert people[0]["name"] == "가상일" and flags == [] and "성명 못 읽음 → 부표 양도인 「가상일」" in people[0]["evidence"]
    _, flags = split.plan([first("가상일"), annex("가상이"), info()], [])  # 둘 다 읽혔는데 다르면 사람이 본다
    assert flags == ["가상일: 부표의 양도인 이름 ['가상이']이 신고서 첫 쪽의 성명과 다릅니다."]


def test_plan_corrects_one_character_misreads_only_when_one_unmatched_name_fits():
    # 「가상태」가 「가상대」로 읽힘. 형제 「가홍태」와는 한 글자 차이지만 둘 다 신고 파일에 있으므로 의심하지 않는다.
    people, flags = split.plan([first("가상대"), annex("가상대"), info(), first("가홍태"), info()], ["가상태", "가홍태"])
    assert [p["name"] for p in people] == ["가상태", "가홍태"] and flags == []
    assert "성명 OCR 「가상대」 → 신고 파일 「가상태」" in people[0]["evidence"]
    people, flags = split.plan([first("가상대"), info(), first("가상대"), info()], ["가상태", "가홍태"])
    assert [p["name"] for p in people] == ["가상태", "가상대"]  # 두 번째는 짝이 남지 않아 그대로 두고 확인 필요
    assert "가상대: 넣은 신고 파일에 없는 이름입니다." in flags
    assert any(f.startswith("가홍태: 신고 파일은 있는데 스캔에서 신고서 첫 쪽을 찾지 못했습니다.") for f in flags)
    _, flags = split.plan([first("가싱대"), info(), first("가홍태"), info()], ["가상태", "가홍태"])  # 두 글자 차이는 못 고친다
    assert "가싱대: 넣은 신고 파일에 없는 이름입니다." in flags


def test_plan_joins_lead_forms_before_the_first_page_and_keeps_them_as_attachment_otherwise():
    # 옛 사건은 지방소득세 신고서를 먼저 출력했고, 수정신고는 국세기본법 수정신고서로 시작한다(2026-10-29 실제 스캔 보정).
    local = info(law="지방세법", form="제40호의11", cont=True)
    amended = info(law="국세기본법", form="제16호", cont=True)
    people, flags = split.plan(
        [local, first("가상일"), annex(), info(), local, info(), amended, first("임시삼"), info()], ["가상일", "임시삼"])
    assert flags == []
    assert [(p["name"], p["report"], p["attach"]) for p in people] == [("가상일", [1, 2, 3], [4, 5, 6]), ("임시삼", [7, 8], [9])]
    assert people[0]["inside"] == ["5쪽 지방세법 별지 제40호의11"]
    assert people[0]["evidence"][0] == "1쪽 지방세법 별지 제40호의11"
    _, flags = split.plan([local, info()], [])
    assert flags == ["1쪽: 첫 신고서보다 앞에 있어 누구의 쪽인지 모릅니다.", "2쪽: 첫 신고서보다 앞에 있어 누구의 쪽인지 모릅니다."]


def test_plan_keeps_other_law_forms_inside_attachments_and_accepts_gift_reports():
    gift = first("가상삼", law="상속세및증여세법", form="제10호")
    people, flags = split.plan([gift, info(law="상속세및증여세법", form="제10호 부표1", annex=True, cont=True),
                                info(law="부동산거래신고등에관한법률", form="제12호"), info()], [])
    assert flags == [] and people[0]["report"] == [1, 2] and people[0]["attach"] == [3, 4]
    assert people[0]["inside"] == ["3쪽 부동산거래신고등에관한법률 별지 제12호"]


def test_plan_keeps_turned_annexes_and_the_marriage_annex_in_the_gift_report():
    # 2026-10-30 증여세 스캔: 첫 쪽 → 부표1(가로 서식을 돌려 찍음) → 부표3(혼인·출산 증여재산공제 명세서) → 첨부.
    gift = first("가상삼", law="상속세및증여세법", form="제10호")
    turned = info(law="상속세및증여세법", form="제10호 부표1(돌림)", annex=True, cont=True)
    marriage = info(law="상속세및증여세법", form="제10호 부표3", annex=True, cont=True)
    people, flags = split.plan([gift, turned, marriage, info(), info(), first("임시사", law="상속세및증여세법", form="제10호"),
                                turned, info()], ["가상삼", "임시사"])
    assert flags == []
    assert [(p["name"], p["report"], p["attach"]) for p in people] == [("가상삼", [1, 2, 3], [4, 5]), ("임시사", [6, 7], [8])]
    assert "2쪽 상속세및증여세법 별지 제10호 부표1(돌림)" in people[0]["evidence"]


def test_signals_read_header_title_and_name_from_merged_rows():
    rows = ["ㆍ 소득세법 시행규최 [별지 제84호서식] <개정 2025.3.21", "(2026년 귀속) 양도소득(국외전출자)과세표준 신고 및 납부계산서",
            "성형 가상일 주민등록번호 900101-1234567 내 • 외국인", "성명 주민등록번호 양도자산 소재지"]
    got = split.signals(rows)
    assert (got["law"], got["form"], got["first"], got["name"]) == ("소득세법", "제84호", True, "가상일")
    local = split.signals(["지방세법 시행규칙 별지 제40호의11서식 (개정 2025.4.30>",
                           "(2026년 귀속)양도소득에 대한 개인지방소득세 과세표준 신고 및 납부계산서"])
    assert (local["form"], local["cont"], local["first"]) == ("제40호의11", True, False)
    other = split.signals(["부동산 거래신고 등에 관한 법률 시행규칙 [별지 제12호서식]", "토지거래계약 허가증"])
    assert (other["law"], other["cont"], other["first"]) == ("부동산거래신고등에관한법률", False, False)
    amended = split.signals(["지방세기본법 시행규칙 [별지 제13호서식]", "지방세 과세표준 수정신고서"])
    assert (amended["cont"], amended["first"]) == (True, False)


def test_signals_fall_back_to_the_big_title_when_the_small_header_is_garbled():
    # 저화질 스캔은 「별지」가 「넓지」로, 「주민등록번호」가 「주민등책번호」로 읽힌다(2026-10-29 실제 스캔 보정, 이름은 가상).
    first_page = split.signals(["소득세법 시행규칙 (넓지 제##호서식# 〈개정 #### #.##.〉",
                                "(2026년 귀속) 양도소득(국외전출자)과세표준 신고 및 납부계산서",
                                "성명 가상일 주민등책번호 ######-####### 내• 외국인"])
    assert (first_page["first"], first_page["law"], first_page["form"], first_page["name"]) == (True, "소득세법", "제84호(제목)", "가상일")
    local = split.signals(["소특세탭 시행규최", "(2026년 귀속)양도소득에 대한 개인지방소득세 과세표준 신고 및 납부계산서"])
    assert (local["cont"], local["first"], local["law"]) == (True, False, "지방세법")
    annex1 = split.signals(["관리번호 양도소득금액 계산명세서", "(양도인 가상일)"])
    assert (annex1["cont"], annex1["annex"], annex1["form"], annex1["alias"]) == (True, True, "제84호 부표1(제목)", "가상일")
    assert not split.signals(["물건지: 서울 강동구 가상동 1-1", "④양도소득금액 123,456"])["cont"]


def test_signals_leave_the_name_empty_when_the_name_cell_is_blank_or_handwritten():
    head = ["■ 소득세법 시행규칙 [별지 제84호서식]", "양도소득과세표준 신고 및 납부계산서"]
    assert split.signals(head + ["성 명 주민 등록번호 ######-#######", "성명 양수자 주민등록번호 ######"])["name"] == ""
    assert split.signals(head + ["성명 주민등록번호 ######-#######"])["name"] == ""
    assert split.signals(head + ["성명 주민호 주민등록번호 ######-#######"])["name"] == "주민호"
    assert split.signals(head + ["성 명 가상 일 주민등록번호 ######-####### 내 • 외국인"])["name"] == "가상일"  # 이름을 띄워 읽음
    assert split.signals(head + ["# 성 명 가상삼 @ 주민등록번호 ######-#######"])["name"] == "가상삼"  # ② 기호가 @로 읽힘
    assert split.signals(head + ["신고인 (양도인) 가상일 주민등록번호 ######"])["name"] == "가상일"  # 성명 라벨을 못 읽음
    gift = ["상속세 및 증여세법 시행규칙 [별지 제10호서식]", "증여세과세표준신고 및 자진납부계산서",
            "수증자 성명 가상삼 주민등록번호 ######-#######", "증여자 성명 가상사 주민등록번호 ######"]
    assert (split.signals(gift)["first"], split.signals(gift)["name"]) == (True, "가상삼")
    marriage = split.signals(["상속세 및 증여세법 시행규칙 [별지 제10호서식 부표 3] <개정 2026. 3. 20.>",
                              "관리 번호 혼인 및 출산 증여재산공제 명세서"])
    assert (marriage["form"], marriage["annex"], marriage["cont"], marriage["first"]) == ("제10호 부표3", True, True, False)


def test_inheritance_reports_are_not_split_but_flagged():
    # 상속세는 서식 구성이 달라 대상이 아니다(2026-10-29 사용자 지시).
    estate = split.signals(["상속세 및 증여세법 시행규칙 [별지 제9호서식]", "상속세과세표준신고 및 자진납부계산서",
                            "성명 가상일 주민등록번호 ######-#######"])
    assert (estate["first"], estate["estate"], estate["name"]) == (False, True, "")
    people, flags = split.plan([estate, info(), first("가상일"), info()], ["가상일"])
    assert flags[0] == "1쪽: 상속세 신고서입니다. 스캔 나누기는 양도소득세·증여세만 합니다."
    assert [(p["name"], p["report"], p["attach"]) for p in people] == [("가상일", [3], [4])]


def test_plan_flags_a_second_report_whose_name_differs_by_one_character():
    people, flags = split.plan([first("가상일"), info(), first("가상이"), info()], [])
    assert [p["name"] for p in people] == ["가상일", "가상이"]
    assert flags == ["가상이: 앞 사람 가상일과 한 글자만 다릅니다(오독이거나 같은 사람의 신고서가 둘)."]


# ---------- 칸 하나의 스캔(신고 파일 하나) ----------

def test_plan_one_keeps_the_first_report_and_attaches_everything_else():
    local = info(law="지방세법", form="제40호의11", cont=True)
    person, flags = split.plan_one([local, first("가상일"), annex("가상일"), info(), info(law="부동산거래신고등에관한법률", form="제12호")],
                                   "가상일")
    assert flags == [] and (person["name"], person["report"], person["attach"]) == ("가상일", [1, 2, 3], [4, 5])
    assert person["inside"] == ["5쪽 부동산거래신고등에관한법률 별지 제12호"]
    assert split.spec([person]) == "가상일:1-3/4-5"


def test_plan_one_fixes_a_blank_or_one_letter_name_with_the_box_taxpayer():
    person, flags = split.plan_one([first(""), info()], "가상일")
    assert flags == [] and person["name"] == "가상일" and "성명 못 읽음 → 신고 파일 「가상일」" in person["evidence"]
    person, flags = split.plan_one([first("가상읠"), info()], "가상일")
    assert flags == [] and "성명 OCR 「가상읠」 → 신고 파일 「가상일」" in person["evidence"]


def test_plan_one_flags_another_name_but_keeps_the_box_taxpayer_in_the_range():
    # 칸이 신고인을 정한다. 첫 쪽 성명이 다르면 다른 사람의 스캔일 수 있어 확인 필요로 두고, 쪽 범위는 칸의 신고인으로 쓴다.
    person, flags = split.plan_one([first("임시삼"), annex("임시삼"), info()], "가상일")
    assert split.spec([person]) == "가상일:1-2/3"
    assert flags == ["신고서 첫 쪽(1쪽)의 성명 「임시삼」이 칸의 신고인 가상일과 다릅니다. 다른 사람의 스캔이 아닌지 보세요."]
    _, flags = split.plan_one([first("가상일"), annex("임시삼"), info()], "가상일")  # 첫 쪽은 맞는데 부표 이름이 다르다
    assert flags == ["부표의 양도인 이름 ['임시삼']이 칸의 신고인 가상일과 다릅니다."]


def test_plan_one_attaches_a_second_report_and_pages_before_the_first_one_with_flags():
    # 수정신고에는 처음 신고서 사본이 들어 있다. 두 사람이 섞인 스캔도 같은 꼴이라 사람이 보고 정한다(2026-10-31 사용자 지시).
    person, flags = split.plan_one([info(), first("가상일"), info(), first("가상일"), annex(), info()], "가상일")
    assert (person["report"], person["attach"]) == ([2], [1, 3, 4, 5, 6])
    assert flags == ["1쪽: 신고서 첫 쪽보다 앞에 있어 첨부서류로 두었습니다. 다른 사람의 쪽이 아닌지 보세요.",
                     "신고서 첫 쪽이 2번 나옵니다(2쪽, 4쪽). 처음 신고서만 신고서로 두고 4쪽부터의 신고서는 첨부서류로 두었습니다. "
                     "수정신고에 든 처음 신고서 사본이면 그대로 두고, 다른 사람의 신고서면 스캔을 사람별로 나눠 칸마다 넣으세요."]


def test_plan_one_without_a_report_attaches_all_pages_and_asks_for_a_look():
    estate = info(estate=True)
    person, flags = split.plan_one([info(), estate, info()], "가상일")
    assert split.spec([person]) == "가상일:/1-3" and person["inside"] == ["2쪽 상속세 신고서"]
    assert flags == ["신고서 첫 쪽을 찾지 못해 모든 쪽을 첨부서류로 두었습니다. 신고서 쪽이 있으면 쪽 범위를 고치세요.",
                     "2쪽: 상속세 신고서입니다. 첨부서류로 두었습니다(상속세 신고서 사본이면 그대로 두세요)."]
    person, flags = split.plan_one([first("가상일"), annex()], "가상일")
    assert person["attach"] == [] and flags == ["가상일: 신고서 뒤에 첨부서류 쪽이 없습니다. 이 칸은 첨부서류를 내지 않습니다."]


# ---------- 돌려 읽기(가짜 OCR) ----------

def fake_reader(monkeypatch, by_turn: dict[int, list[str]]) -> list[int]:
    turns = []
    monkeypatch.setattr(split, "strip_image", lambda page, turn=0: turns.append(turn) or turn)
    monkeypatch.setattr(split, "ocr_rows", lambda turn: by_turn.get(turn, []))
    return turns


ANNEX1 = ["상속세 및 증여세법 시행규칙 [별지 제10호서식 부표 1] <개정 2026. 3. 20.>", "관리 번호 증여재산 및 평가명세서"]


def test_turned_page_is_read_from_the_side_strip_and_marked(monkeypatch):
    turns = fake_reader(monkeypatch, {0: ["K卜」비"], 90: ANNEX1})
    got = split.read_page(object())
    assert turns == [0, 90] and (got["law"], got["form"], got["cont"]) == ("상속세및증여세법", "제10호 부표1(돌림)", True)
    turns = fake_reader(monkeypatch, {-90: ANNEX1})  # 반대로 돌려 찍은 쪽은 오른쪽 띠
    assert split.read_page(object())["form"] == "제10호 부표1(돌림)" and turns == [0, 90, -90]


def test_upright_pages_and_plain_attachments_keep_the_first_reading(monkeypatch):
    turns = fake_reader(monkeypatch, {0: ANNEX1})  # 바로 선 서식은 돌려 읽지 않는다
    assert split.read_page(object())["form"] == "제10호 부표1" and turns == [0]
    turns = fake_reader(monkeypatch, {0: ["부동산 거래신고 등에 관한 법률 시행규칙 [별지 제12호서식]"]})  # 머리글이 바로 읽힌 다른 법률 별지
    assert split.read_page(object())["form"] == "제12호" and turns == [0]
    turns = fake_reader(monkeypatch, {0: ["부동산 매매계약서"], 90: ["웨딩 계약서 고객은"]})  # 돌려도 세법 서식이 아니면 첫 읽기
    got = split.read_page(object())
    assert turns == [0, 90, -90] and (got["form"], got["cont"]) == ("", False)


# ---------- 쪽 범위·신고 파일 ----------

def test_spec_round_trips_and_rejects_bad_text():
    people = [{"name": "가상일", "report": [1, 2, 3], "attach": [4, 5, 7]}, {"name": "", "report": [8], "attach": []}]
    text = split.spec(people)
    assert text == "가상일:1-3/4-5,7;?:8/"
    assert [(p["name"], p["report"], p["attach"]) for p in split.parse_spec(text)] == [
        ("가상일", [1, 2, 3], [4, 5, 7]), ("?", [8], [])]
    for bad in ("가상일 1-3/4", "가상일:1-3", "가상일:a/1", "가상일:3-1/4", ""):
        with pytest.raises(ValueError):
            split.parse_spec(bad)


def test_taxpayers_reads_transfer_and_gift_names_and_skips_other_files(tmp_path):
    transfer = transfer_filing(tmp_path / "t.01", "가상일")
    gift = gift_filing(tmp_path / "g.01", "가상이")
    estate = tmp_path / "e.01"
    estate.write_bytes(b"01G101000" + b"1" * 40 + b"\r\n")
    local = tmp_path / "l.Y13"
    local.write_bytes(b"01C116300" + b" " * 20)
    assert split.taxpayers([transfer, estate, local, gift]) == {"가상일": transfer, "가상이": gift}
    with pytest.raises(ValueError, match="둘입니다"):
        split.taxpayers([transfer, transfer_filing(tmp_path / "t2.01", "가상일")])
    with pytest.raises(ValueError, match="신고 파일\\(.01\\)이 없습니다"):
        split.taxpayers([estate, local])


def test_usage_needs_a_scan_filings_and_both_apply_flags(capsys):
    assert split.main([]) == 2
    assert split.main(["scan.pdf"]) == 2
    assert split.main(["a.01", "b.01"]) == 2
    assert split.main(["scan.pdf", "a.01", "--apply", "가상일:1/2"]) == 2  # --digest 없이는 쓰지 않는다
    assert "신고서" in capsys.readouterr().out


# ---------- 쓰기(가상 PDF, OCR 없음) ----------

def image_pdf(path: Path, labels: list[str]) -> Path:
    """쪽마다 다른 회색 이미지를 넣은 PDF(스캔과 같은 꼴)."""
    fitz = pytest.importorskip("pymupdf")
    doc = fitz.open()
    for i, _ in enumerate(labels):
        pix = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 40, 60), False)
        pix.set_rect(pix.irect, ((i * 23) % 256,))
        doc.new_page(width=595, height=842).insert_image(fitz.Rect(0, 0, 595, 842), pixmap=pix)
    doc.save(path)
    doc.close()
    return path


def prints(path: Path) -> list[str]:
    fitz = pytest.importorskip("pymupdf")
    with fitz.open(path) as doc:
        return [split.page_print(doc, i) for i in range(doc.page_count)]


def test_write_puts_each_person_next_to_their_filing_and_never_overwrites(tmp_path):
    fitz = pytest.importorskip("pymupdf")
    scan = image_pdf(tmp_path / "scan.pdf", list("abcdef"))
    folders = {"가상일": tmp_path / "a", "가상이": tmp_path / "b"}
    people = split.parse_spec("가상일:1-2/3-4;가상이:5/6")
    with fitz.open(scan) as doc:
        files = split.write(doc, people, folders)
    source = prints(scan)
    assert [(Path(f["path"]).relative_to(tmp_path).as_posix(), f["pages"], f["reused"]) for f in files] == [
        ("a/가상일님_신고서.pdf", [1, 2], False), ("a/가상일님_첨부서류.pdf", [3, 4], False),
        ("b/가상이님_신고서.pdf", [5], False), ("b/가상이님_첨부서류.pdf", [6], False)]
    assert prints(tmp_path / "a" / "가상일님_첨부서류.pdf") == source[2:4]
    assert not list(tmp_path.rglob("*.part"))

    with fitz.open(scan) as doc:  # 같은 쪽으로 다시 나누면 있는 파일을 그대로 쓴다
        again = split.write(doc, people, folders)
    assert [f["reused"] for f in again] == [True] * 4 and len(list(tmp_path.rglob("*.pdf"))) == 5

    other = split.parse_spec("가상일:1/2-4;가상이:5/6")  # 쪽이 다르면 덮어쓰지 않고 번호를 붙인다
    with fitz.open(scan) as doc:
        changed = split.write(doc, other, folders)
    assert [Path(f["path"]).name for f in changed[:2]] == ["가상일님_신고서 (2).pdf", "가상일님_첨부서류 (2).pdf"]
    assert prints(tmp_path / "a" / "가상일님_첨부서류.pdf") == source[2:4]  # 처음 파일은 그대로다
    assert prints(tmp_path / "a" / "가상일님_첨부서류 (2).pdf") == source[1:4]


@pytest.mark.parametrize("text, message", [
    ("가상일:1-2/3-4;가상이:5/", "한 번씩 모두"),  # 6쪽 빠짐
    ("가상일:1-2/3-4;가상이:4-5/6", "한 번씩 모두"),  # 4쪽 겹침
    ("가상일:1-2/3-4;남남:5/6", "신고인이 아닙니다"),
    ("가상일:1-2/3;가상일:4-5/6", "두 번 나옵니다"),
    ("?:1-2/3-4;가상이:5/6", "신고인이 아닙니다"),
])
def test_write_checks_every_page_and_name_before_writing(tmp_path, text, message):
    fitz = pytest.importorskip("pymupdf")
    scan = image_pdf(tmp_path / "scan.pdf", list("abcdef"))
    with fitz.open(scan) as doc, pytest.raises(ValueError, match=message):
        split.write(doc, split.parse_spec(text), {"가상일": tmp_path, "가상이": tmp_path})
    assert [p.name for p in tmp_path.iterdir()] == ["scan.pdf"]


def test_failed_copy_check_removes_the_partial_file(tmp_path, monkeypatch):
    fitz = pytest.importorskip("pymupdf")
    scan = image_pdf(tmp_path / "scan.pdf", list("ab"))
    monkeypatch.setattr(split, "_same", lambda path, prints: False)
    with fitz.open(scan) as doc, pytest.raises(RuntimeError, match="원본과 다릅니다"):
        split.write(doc, split.parse_spec("가상일:1/2"), {"가상일": tmp_path / "out"})
    assert list((tmp_path / "out").iterdir()) == []


def test_apply_refuses_a_scan_that_changed_after_the_plan(tmp_path, capsys):
    pytest.importorskip("pymupdf")
    scan = image_pdf(tmp_path / "scan.pdf", list("ab"))
    filing = transfer_filing(tmp_path / "t.01", "가상일")
    code = split.main([str(scan), str(filing), "--apply", "가상일:1/2", "--digest", "0" * 64])
    assert code == 1 and "스캔 파일이 바뀌었습니다" in capsys.readouterr().out
    assert not list(tmp_path.glob("*님_*.pdf"))
    code = split.main([str(scan), str(filing), "--apply", "가상일:1/2", "--digest", split.digest(scan)])
    out = capsys.readouterr().out
    result = json.loads(out.splitlines()[-1][len("RESULT "):])
    assert code == 0 and [f["kind"] for f in result["files"]] == ["신고서", "첨부서류"]
    assert Path(result["files"][1]["path"]) == tmp_path / "가상일님_첨부서류.pdf"


# ---------- OCR까지(가상 스캔) ----------

def scan_pdf(path: Path, pages: list[list[tuple]]) -> Path:
    """쪽마다 (x, y, 크기, 글자, 회전)을 그린 뒤 이미지로만 구워 스캔과 같은 꼴의 PDF를 만든다."""
    fitz = pytest.importorskip("pymupdf")
    doc = fitz.open()
    for lines in pages:
        drawn = fitz.open()
        page = drawn.new_page(width=595, height=842)
        for x, y, size, text, *turn in lines:
            page.insert_text((x, y), text, fontsize=size, fontname="malgun", fontfile=str(FONT), rotate=turn[0] if turn else 0)
        pix = page.get_pixmap(matrix=fitz.Matrix(3, 3), colorspace=fitz.csGRAY)
        drawn.close()
        doc.new_page(width=595, height=842).insert_image(fitz.Rect(0, 0, 595, 842), pixmap=pix)
    doc.save(path)
    doc.close()
    return path


def transfer_pages(name: str) -> list[list[tuple]]:
    """양도소득세 신고서 3쪽(84호·부표1·지방세법 40호의11) + 첨부 2쪽(계산표·거래신고법 별지)."""
    return [
        [(40, 50, 9, "■ 소득세법 시행규칙 [별지 제84호서식] <개정 2025. 3. 21.>"),
         (120, 95, 16, "(2026년 귀속) 양도소득(국외전출자)과세표준 신고 및 납부계산서"),
         (60, 140, 11, f"성명 {name} 주민등록번호 {RRN} 내·외국인 [v] 내국인")],
        [(40, 50, 9, "■ 소득세법 시행규칙 [별지 제84호서식 부표 1] <개정 2024. 3. 22.>"),
         (200, 95, 16, "양도소득금액 계산명세서"), (420, 115, 10, f"(양도인 : {name})")],
        [(40, 50, 9, "■ 지방세법 시행규칙 [별지 제40호의11서식] <개정 2025. 4. 30.>"),
         (100, 95, 16, "(2026년 귀속)양도소득에 대한 개인지방소득세 과세표준 신고 및 납부계산서"),
         (60, 140, 11, f"성명 {name} 주민등록번호 {RRN}")],
        [(40, 70, 14, "물건지: 서울 강동구 가상동 1-1, 지하층 2호"), (40, 110, 11, "구분      세율      비고")],
        [(40, 50, 9, "■ 부동산 거래신고 등에 관한 법률 시행규칙 [별지 제12호서식]"), (200, 95, 16, "토지거래계약 허가증")],
    ]


def gift_pages(name: str) -> list[list[tuple]]:
    """증여세 신고서 3쪽(10호·돌려 찍은 부표1·부표3) + 첨부 2쪽(돌려 찍은 계약서·증명서). 2026-10-30 실제 스캔의 짜임."""
    return [
        [(40, 50, 9, "■ 상속세 및 증여세법 시행규칙 [별지 제10호서식] <개정 2026. 3. 20.>"),
         (130, 95, 16, "증여세과세표준신고 및 자진납부계산서"),
         (60, 140, 11, f"수증자 성명 {name} 주민등록번호 {RRN}")],
        [(40, 800, 9, "■ 상속세 및 증여세법 시행규칙 [별지 제10호서식 부표 1] <개정 2026. 3. 20.>", 90),
         (90, 600, 16, "증여재산 및 평가명세서", 90)],
        [(40, 50, 9, "■ 상속세 및 증여세법 시행규칙 [별지 제10호서식 부표 3] <개정 2026. 3. 20.>"),
         (180, 95, 16, "혼인 및 출산 증여재산공제 명세서")],
        [(60, 700, 16, "웨딩 계약서", 90), (110, 780, 11, "고객은 예식일로부터 30일 전까지 계약을 해제할 수 있습니다", 90)],
        [(200, 90, 18, "가족관계증명서")],
    ]


@pytest.fixture(scope="module")
def mixed(tmp_path_factory) -> tuple[Path, Path, Path]:
    """가상일 증여 5쪽(1~3 신고서, 4~5 첨부) + 임시사 양도 5쪽(6~8 신고서, 9~10 첨부)과 두 사람의 신고 파일."""
    folder = tmp_path_factory.mktemp("scan")
    scan = scan_pdf(folder / "scan.pdf", gift_pages("가상일") + transfer_pages("임시사"))
    return scan, gift_filing(folder / "증여_가상일.01", "가상일"), transfer_filing(folder / "양도_임시사.01", "임시사")


def run(argv: list[str], capsys) -> tuple[int, str, dict | None]:
    code = split.main(argv)
    out = capsys.readouterr().out
    results = [json.loads(line[7:]) for line in out.splitlines() if line.startswith("RESULT ")]
    return code, out, results[-1] if results else None


@needs_ocr
def test_preview_then_apply_splits_a_gift_and_transfer_scan_by_filing(mixed, tmp_path, capsys):
    scan, gift, transfer = mixed
    code, out, result = run([str(scan), str(gift), str(transfer), "--out", str(tmp_path)], capsys)
    assert code == 0 and result["flags"] == [] and "확인 필요" not in out
    assert result["spec"] == "가상일:1-3/4-5;임시사:6-8/9-10"
    assert "2쪽 상속세및증여세법 별지 제10호 부표1(돌림)" in result["people"][0]["evidence"]
    assert "3쪽 상속세및증여세법 별지 제10호 부표3" in result["people"][0]["evidence"]
    assert result["people"][1]["inside"] == ["10쪽 부동산거래신고등에관한법률 별지 제12호"]
    assert result["people"][0]["filing"] == str(gift) and result["people"][0]["folder"] == str(tmp_path)
    assert not list(tmp_path.glob("*.pdf"))  # 안만 보고 쓰지 않는다
    # sha256(16진수)에 숫자 13자리가 우연히 이어질 수 있어 빼고 본다(전체 실행에서 한 번 걸렸다)
    assert RRN not in out and not re.search(r"\d{6}-?\d{7}", out.replace(result["digest"], ""))

    code, out, written = run([str(scan), str(gift), str(transfer), "--out", str(tmp_path), "--apply", result["spec"],
                              "--digest", result["digest"]], capsys)
    assert code == 0 and sorted(p.name for p in tmp_path.glob("*.pdf")) == [
        "가상일님_신고서.pdf", "가상일님_첨부서류.pdf", "임시사님_신고서.pdf", "임시사님_첨부서류.pdf"]
    source = prints(scan)
    assert prints(tmp_path / "가상일님_신고서.pdf") == source[0:3]
    assert prints(tmp_path / "임시사님_첨부서류.pdf") == source[8:10]


@needs_ocr
def test_preview_flags_a_filing_whose_report_is_not_in_the_scan(mixed, tmp_path, capsys):
    scan, gift, transfer = mixed
    absent = gift_filing(tmp_path / "증여_없는사람.01", "없는사람")
    code, out, result = run([str(scan), str(gift), str(transfer), str(absent)], capsys)
    assert code == 1 and len(result["flags"]) == 1
    assert result["flags"][0].startswith("없는사람: 신고 파일은 있는데 스캔에서 신고서 첫 쪽을 찾지 못했습니다.")
    assert "확인 필요: 없는사람" in out


@needs_ocr
def test_preview_with_one_filing_takes_the_whole_scan_as_that_taxpayers(tmp_path, capsys):
    # 일괄 신고 창의 칸: 스캔 하나와 신고 파일 하나(2026-10-31 사용자 지시).
    scan = scan_pdf(tmp_path / "scan.pdf", gift_pages("가상일"))
    gift = gift_filing(tmp_path / "증여_가상일.01", "가상일")
    code, out, result = run([str(scan), str(gift), "--out", str(tmp_path / "out")], capsys)
    assert code == 0 and result["flags"] == [] and result["spec"] == "가상일:1-3/4-5" and result["names"] == ["가상일"]
    assert RRN not in out


@needs_ocr
def test_preview_with_one_filing_flags_a_scan_that_holds_two_people(mixed, capsys):
    # 10월 30일처럼 두 사람이 한 스캔에 든 것을 한 칸에 넣으면, 둘째 신고서부터 첨부서류가 되므로 사람이 보고 정한다.
    scan, gift, _ = mixed
    code, out, result = run([str(scan), str(gift)], capsys)
    assert code == 1 and result["spec"] == "가상일:1-3/4-10"
    assert result["flags"][0].startswith("신고서 첫 쪽이 2번 나옵니다(1쪽, 6쪽).") and "확인 필요: 신고서 첫 쪽이" in out
