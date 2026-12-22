"""신고서와 첨부서류를 함께 찍은 스캔 PDF를 「이름님_신고서.pdf」·「이름님_첨부서류.pdf」로 나눈다.

py -m hometax.split <스캔.pdf> <신고파일.01...> [--out 폴더]                       # 나누는 안만 본다(쓰지 않음)
py -m hometax.split <스캔.pdf> <신고파일.01...> [--out 폴더] --apply <쪽 범위> --digest <sha256>

일괄 신고 창은 칸마다 그 칸의 스캔과 신고 파일 하나로 이 명령을 불러 안을 사용자에게 보이고, 승인받은 쪽 범위
(「이름:1-3/4-11」, 신고서 쪽/첨부서류 쪽)와 안을 만든 스캔의 sha256을 --apply로 넘긴다. 나눈 첨부서류는 일괄 신고가
그 칸의 신고가 접수된 뒤 제출한다(`hometax.batch --attach`).
- 신고 파일이 하나면(칸) 스캔 전체가 그 신고인의 것이다(2026-10-31 사용자 지시). 처음 나온 신고서만 신고서로 두고
  나머지 쪽은 모두 첨부서류로 둔다. 신고서 첫 쪽이 없거나 둘 이상이거나, 첫 쪽 성명이 신고인과 다르거나, 첫 신고서
  앞에 쪽이 있으면 확인 필요다(`plan_one`).
- 신고 파일이 여럿이면 여러 사람이 섞인 스캔을 첫 쪽마다 사람별로 나눈다(`plan`, 명령줄 전용).

쪽 판정은 사건폴더정리 스킬의 `scripts/split_scan.py`(2026-10-29, 실제 스캔으로 보정)를 옮겼다.
- 쪽마다 위쪽 30%만 Windows OCR(한국어)로 읽는다. OCR 원문은 출력·저장하지 않는다(주민등록번호가 섞인다).
- 위쪽 띠에서 머리글을 못 읽은 쪽은 왼쪽 띠를 돌려, 그래도 없으면 오른쪽 띠를 반대로 돌려 다시 읽는다. 가로
  서식을 세로 용지에 돌려 찍은 쪽이다(증여세 부표1 「증여재산 및 평가명세서」, 2026-10-30 실측). 근거에 「(돌림)」.
- 양도소득세와 증여세 스캔만 나눈다. 상속세 신고서가 보이면 확인 필요다.
- 신고서 첫 쪽: 양도소득세는 소득세법 별지 제84호, 증여세는 상속세 및 증여세법 별지 제10호(부표 아님) + 제목에
  「납부계산서」. 신고서는 첫 쪽부터 세법 시행규칙 별지 서식이 이어지는 동안이다(부표, 지방소득세 신고서 포함).
  첫 쪽 바로 앞의 지방세법·지방세기본법·국세기본법 별지(먼저 출력한 지방소득세 신고서, 수정신고서)도 같은 신고서다.
- 첨부서류: 신고서가 끝난 뒤부터 다음 첫 쪽 전까지. 다른 법률의 별지(부동산 거래신고 등)는 첨부다.
- 성명은 넣은 양도소득세·증여세 신고 파일의 신고인 성명(양도 01·증여 02 레코드)을 믿을 이름으로 쓴다. 첫 쪽
  성명 칸이 비거나 오독이면 부표 이름이나 짝이 남은 이름으로 채우고 근거에 적는다. 그래도 맞지 않으면 확인 필요다.
- 쓰기: 안을 만든 뒤 스캔이 바뀌었으면(sha256) 쓰지 않는다. 쪽 범위는 원본의 모든 쪽을 한 번씩만 덮어야 하고,
  이름은 신고 파일의 신고인이어야 한다. --out이 없으면 사람마다 그 사람의 신고 파일과 같은 폴더(접수증·납부서와
  같은 곳)에 쓴다. 같은 이름 파일은 덮어쓰지 않는다. 쪽이 같으면 그 파일을 그대로 쓰고, 다르면 (2), (3)…을 붙인다.
- 쪽 이미지는 그대로 옮기고, 쓴 뒤 쪽마다 이미지·내용 바이트를 원본과 대조한다. 다르면 지우고 멈춘다.
- 실행: 전용 환경 .venv(requirements-browser.txt의 pymupdf·winrt)와 Windows 한국어 OCR 언어팩.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import time
from pathlib import Path

STRIP = 0.30  # 위쪽 띠 비율. 머리글·제목·신고인 행까지 들어온다
WIDTH = 2200  # OCR 이미지 폭(px). 작은 머리글(별지 번호)까지 읽힌다
TURNS = (90, -90)  # 머리글을 못 읽은 쪽을 다시 읽는 회전: 왼쪽 띠(아래→위 글자), 오른쪽 띠(위→아래 글자)
TAX_LAWS = ("소득세법", "지방세법", "지방세기본법", "상속세및증여세법", "조세특례제한법", "국세기본법", "농어촌특별세법")
FIRST_LAWS = ("소득세법", "상속세및증여세법")  # 이 법령의 별지 신고서가 새 사람의 시작이다(지방세법은 뒤따르는 쪽)
LEAD_LAWS = ("지방세법", "지방세기본법", "국세기본법")  # 첫 쪽 바로 앞에 오면 같은 신고서다(지방소득세 신고서·수정신고서, 2026-10-29 실제 스캔 보정)
STOP = {"성명", "성형", "주민", "주민등록번호", "등록번호", "생년월일", "법인명", "신고인", "양도인", "양수인", "수증자", "증여자"}
INSTALL = "전자신고 폴더의 setup.ps1을 한 번 실행(전용 환경 .venv에 설치)"
NUMBER = r"주\s*민\s*등\s*\S?\s*번\s*호|등\s*록\s*번\s*호"  # 주민등록번호 라벨(「주민등책번호」 같은 오독 포함)
TITLE_FIRST = (  # 머리글의 별지 번호가 뭉개진 저화질 스캔(「넓지」)은 큰 제목으로 첫 쪽을 정한다(2026-10-29 실제 스캔 보정)
    (r"양도소득.{0,12}과세표준\s*신고\s*및\s*납부계산서", "소득세법", "제84호"),
    (r"증여세\s*과세표준\s*신고\s*및\s*자진납부계산서", "상속세및증여세법", "제10호"),
)
TITLE_CONT = (  # 큰 제목으로 정하는 신고서의 이어지는 쪽: (제목, 법령, 서식, 부표 여부). 긴 제목을 먼저 둔다
    (r"개인지방소득세\s*과세표준\s*신고\s*및\s*납부계산서", "지방세법", "제40호의11", False),
    (r"주식등\s*양도소득금액\s*계산명세서", "소득세법", "제84호 부표2", True),
    (r"양도소득금액\s*계산명세서", "소득세법", "제84호 부표1", True),
    (r"필요경비계산\s*상세\s*명세서", "소득세법", "제84호 부표3", True),
    (r"수정신고서\s*및\s*추가자진납부계산서", "국세기본법", "제16호", False),
    (r"세액감면신청서", "조세특례제한법", "제13호", False),
    (r"증여재산\s*및\s*평가명세서", "상속세및증여세법", "제10호 부표1", True),
)


def _pdf():
    """pymupdf는 쓸 때 읽는다. 일괄 신고 창(화면용 .venv)은 쪽 범위 검사(parse_spec·check_spec)만 쓴다."""
    try:
        import pymupdf
    except ImportError:
        raise RuntimeError(f"PDF 모듈(pymupdf)이 없습니다. 설치: {INSTALL}") from None
    return pymupdf


def ocr_rows(pix) -> list[str]:
    """OCR 줄을 같은 높이끼리 한 행으로 합쳐 x 순서로 잇는다(「성명 | ○○○ | 주민등록번호」가 한 행이 된다)."""
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.graphics.imaging import BitmapDecoder
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream
    except ImportError as exc:
        raise RuntimeError(f"Windows OCR 모듈이 없습니다({exc.name}). 설치: {INSTALL}") from None

    async def run():
        engine = OcrEngine.try_create_from_language(Language("ko"))
        if engine is None:
            raise RuntimeError("Windows OCR 한국어 언어팩이 없습니다(설정 > 시간 및 언어 > 언어에서 한국어를 추가).")
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream)
        writer.write_bytes(pix.tobytes("png"))
        await writer.store_async()
        await writer.flush_async()
        writer.detach_stream()
        stream.seek(0)
        decoder = await BitmapDecoder.create_async(stream)
        result = await engine.recognize_async(await decoder.get_software_bitmap_async())
        return [(min(w.bounding_rect.y for w in line.words), min(w.bounding_rect.x for w in line.words), line.text)
                for line in result.lines if line.words]

    lines = sorted(asyncio.run(run()))
    tol = WIDTH * 0.008
    rows: list[list] = []
    for y, x, text in lines:
        if rows and abs(y - rows[-1][0]) <= tol:
            rows[-1][1].append((x, text))
        else:
            rows.append([y, [(x, text)]])
    return [" ".join(t for _, t in sorted(parts)) for _, parts in rows]


def signals(rows: list[str]) -> dict:
    """행 글자에서 쪽 신호를 뽑는다: law(별지 법령), form(서식 번호), annex(부표), first(신고서 첫 쪽),
    cont(신고서 이어지는 쪽), name(첫 쪽 성명), alias(부표의 양도인), title(첫 쪽 제목), estate(상속세 신고서)."""
    text = " ".join(rows)
    flat = re.sub(r"\s+", "", text)
    info = {"law": "", "form": "", "annex": False, "first": False, "cont": False, "name": "", "alias": "", "title": ""}
    for row in rows:
        m = re.search(r"별지\s*제?\s*(\d+)\s*호(?:\s*의\s*(\d+))?", row)
        if m:
            law = re.sub(r"시행.*$", "", row.split("별지")[0])
            info["law"] = re.sub(r"[^가-힣]", "", law)
            info["form"] = f"제{m.group(1)}호" + (f"의{m.group(2)}" if m.group(2) else "")
            annex = re.search(r"부표\s*(\d+)", row)
            if annex:
                info["form"] += f" 부표{annex.group(1)}"
                info["annex"] = True
            break
    tax = any(k in info["law"] for k in TAX_LAWS)
    if not tax:  # 머리글이 없거나 뭉개졌으면 큰 제목으로 서식을 정한다. 근거에 「(제목)」을 붙인다
        for pattern, law, form, annex in TITLE_CONT:
            if re.search(pattern, text):
                info.update(law=law, form=form + "(제목)", annex=annex)
                tax = True
                break
        else:
            for pattern, law, form in TITLE_FIRST:
                if re.search(pattern, text) and "지방소득세" not in flat:
                    info.update(law=law, form=form + "(제목)", annex=False)
                    tax = True
                    break
    info["cont"] = tax
    info["estate"] = "상속세과세표준신고" in flat  # 상속세 신고서(별지 제9호)는 다루지 않는다
    info["first"] = (tax and not info["annex"] and not info["estate"] and "납부계산서" in flat
                     and "지방소득세" not in flat and any(k in info["law"] for k in FIRST_LAWS))
    if info["first"]:
        t = re.search(r"([가-힣()]*과세표준[가-힣 ]*납부계산서)", text)
        info["title"] = t.group(1).strip() if t else "납부계산서"
        for row in rows:  # 첫 「…등록번호」 행이 신고인(양도인·수증자) 행이다. 못 읽어도 아래 행(양수인·증여자)에서 찾지 않는다
            if re.search(NUMBER, row):
                info["name"] = name_before_number(row)
                break
    m = re.search(r"양도인\s*[:：]?\s*([가-힣]{2,5})\)", text)  # 부표의 「(양도인 : ○○○)」
    if m:
        info["alias"] = m.group(1)
    return info


def name_before_number(row: str) -> str:
    """「성명 ○○○ 주민등록번호 …」 행의 ○○○. 「성명」 라벨 뒤의 한글을 모은다(OCR이 「가상 일」처럼 띄우거나 「가상삼 @ 주민…」처럼
    기호를 끼워도 읽는다). 성명 칸이 비면(손글씨 등) 「주민」을 이름으로 잡지 않고 빈 값을 준다(2026-10-29 실제 스캔 보정)."""
    prefix = row[:re.search(NUMBER, row).start()]
    prefix = re.sub(r"주\s*민\s*$", "", prefix)
    label = re.search(r"성\s*[명형]", prefix)
    tokens = re.findall(r"[가-힣]+", prefix[label.end():] if label else prefix)
    if not tokens:
        return ""
    name = "".join(tokens) if label else tokens[-1]
    if not 2 <= len(name) <= 5:
        name = tokens[-1]
    return name if 2 <= len(name) <= 5 and name not in STOP else ""


def strip_image(page, turn: int = 0):
    """turn 0: 위쪽 띠. 90: 왼쪽 띠를 돌려 아래→위로 찍힌 머리글을 바로 세운다. -90: 오른쪽 띠를 반대로 돌린다.
    띠 좌표는 보이는 쪽 기준이라 PDF 회전 속성(/Rotate)이 있는 쪽도 같다(2026-10-30 가상 쪽으로 확인)."""
    fitz = _pdf()
    r = page.rect
    if turn == 0:
        clip, zoom = fitz.Rect(0, 0, r.width, r.height * STRIP), WIDTH / r.width
    elif turn == 90:
        clip, zoom = fitz.Rect(0, 0, r.width * STRIP, r.height), WIDTH / r.height
    else:
        clip, zoom = fitz.Rect(r.width * (1 - STRIP), 0, r.width, r.height), WIDTH / r.height
    return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom).prerotate(turn), clip=clip, colorspace=fitz.csGRAY)


def read_page(page) -> dict:
    """위쪽 띠로 읽는다. 머리글(별지)도 세법 서식 제목도 못 읽었으면 돌려 읽고, 세법 서식이 나올 때만 그 결과를 쓴다."""
    info = signals(ocr_rows(strip_image(page)))
    if info["cont"] or info["estate"] or info["form"]:  # 세법 서식이거나 바로 선 다른 법률 별지다
        return info
    for turn in TURNS:
        turned = signals(ocr_rows(strip_image(page, turn)))
        if turned["cont"] or turned["estate"]:
            turned["form"] += "(돌림)"
            return turned
    return info


def plan(infos: list[dict], names: list[str]) -> tuple[list[dict], list[str]]:
    """쪽 신호 → 사람별 신고서·첨부서류 쪽 번호와 확인 필요 사유. names는 신고 파일의 신고인 성명이다."""
    people: list[dict] = []
    flags: list[str] = []
    person, in_report = None, False
    pending: list[int] = []  # 첫 쪽 바로 앞에 올 수 있는 세법 별지 쪽(지방소득세 신고서·수정신고서). 첫 쪽이 안 오면 첨부다

    def evidence(no: int) -> str:
        return f"{no}쪽 {infos[no - 1]['law']} 별지 {infos[no - 1]['form']}"

    def flush() -> None:
        for p in pending:
            if person is None:
                flags.append(f"{p}쪽: 첫 신고서보다 앞에 있어 누구의 쪽인지 모릅니다.")
            else:
                person["attach"].append(p)
                person["inside"].append(evidence(p))
        pending.clear()

    for no, info in enumerate(infos, 1):
        if info.get("estate"):
            flags.append(f"{no}쪽: 상속세 신고서입니다. 스캔 나누기는 양도소득세·증여세만 합니다.")
            continue
        if info["first"]:
            person = {"name": info["name"], "ocr": info["name"], "first_page": no, "report": pending + [no], "attach": [],
                      "aliases": set(), "inside": [],
                      "evidence": [evidence(p) for p in pending] + [f"{evidence(no)} 「{info['title']}」"]}
            pending.clear()
            people.append(person)
            in_report = True
        elif in_report and info["cont"]:
            person["report"].append(no)
            person["evidence"].append(evidence(no))
            if info["alias"]:
                person["aliases"].add(info["alias"])
        elif info["cont"] and any(k in info["law"] for k in LEAD_LAWS):
            pending.append(no)
        else:
            flush()
            if person is None:
                flags.append(f"{no}쪽: 첫 신고서보다 앞에 있어 누구의 쪽인지 모릅니다.")
                continue
            in_report = False
            person["attach"].append(no)
            if info["form"]:
                person["inside"].append(evidence(no))
    flush()
    taken = lambda: {p["name"] for p in people if p["name"]}  # noqa: E731
    for person in people:  # 부표의 「(양도인 : ○○○)」은 두 번째 읽기다. 첫 쪽 성명이 비거나 신고 파일에 없으면 믿을 만한 부표 이름을 쓴다
        name, aliases = person["name"], set(person["aliases"])
        if len(aliases) != 1 or (names and name in names):
            continue
        alias = next(iter(aliases))
        if (names and alias in names and alias not in taken()) or (not names and not name):
            person["evidence"].append(f"성명 {'OCR 「' + name + '」' if name else '못 읽음'} → 부표 양도인 「{alias}」")
            person["name"] = alias
    for person in people:  # 신고 파일에 없는 이름이 아직 짝 없는 이름 하나와 한 글자만 다르면 OCR 오독으로 보고 그 이름을 쓴다(근거에 남긴다)
        name = person["name"]
        if name and names and name not in names:
            candidates = [k for k in names if k not in taken() and _close(k, name)]
            if len(candidates) == 1:
                person["name"] = candidates[0]
                person["evidence"].append(f"성명 OCR 「{name}」 → 신고 파일 「{candidates[0]}」")
    nameless = [p for p in people if not p["name"]]
    unmatched = [k for k in names if k not in taken()]
    if len(nameless) == 1 and len(unmatched) == 1:  # 성명 칸이 빈 신고서가 하나뿐이고 짝 없는 이름도 하나뿐이면 그 이름이다
        nameless[0]["name"] = unmatched[0]
        nameless[0]["evidence"].append(f"성명 못 읽음 → 신고 파일 「{unmatched[0]}」")
    seen: dict[str, int] = {}
    for person in people:
        if person["name"]:
            seen[person["name"]] = seen.get(person["name"], 0) + 1
    unmatched = [k for k in names if k not in seen]
    for person in people:
        name = person["name"]
        if not name:
            flags.append(f"{person['first_page']}쪽: 신고서 첫 쪽인데 성명을 읽지 못했습니다.")
        if name and person["aliases"] - {name, person["ocr"]}:  # 첫 쪽 OCR과도, 고친 이름과도 다른 부표 이름
            flags.append(f"{name}: 부표의 양도인 이름 {sorted(person['aliases'])}이 신고서 첫 쪽의 성명과 다릅니다.")
        if names and name and name not in names:
            hint = [k for k in unmatched if _close(k, name)]
            flags.append(f"{name}: 넣은 신고 파일에 없는 이름입니다." + (f" {hint[0]}의 오독일 수 있습니다." if hint else ""))
        if not person["attach"]:
            flags.append(f"{name or '?'}: 신고서 뒤에 첨부서류 쪽이 없습니다.")
    for name, count in seen.items():
        if count > 1:
            flags.append(f"{name}: 신고서 첫 쪽이 {count}번 나옵니다(기신고 사본이 첨부에 섞였거나 같은 사람이 둘).")
    for i, prev in enumerate(people):  # 수정신고 파일의 당초 신고서 사본이 한 글자 오독으로 다른 사람이 되는 일(2026-10-29 실측)
        for cur in people[i + 1:]:
            a, b = prev["name"], cur["name"]
            if a and b and a != b and _close(a, b) and not (a in names and b in names):  # 둘 다 신고 파일에 있으면 형제 등 실제 두 사람
                flags.append(f"{b}: 앞 사람 {a}과 한 글자만 다릅니다(오독이거나 같은 사람의 신고서가 둘).")
    for name in names:
        if name not in seen:
            flags.append(f"{name}: 신고 파일은 있는데 스캔에서 신고서 첫 쪽을 찾지 못했습니다. 스캔에 없는 사람이면 "
                         "쪽 범위에서 빼고, 첫 쪽을 못 읽은 것이면 쪽 범위를 고치세요(그대로 두면 앞 사람의 첨부서류에 섞입니다).")
    return people, flags


def plan_one(infos: list[dict], name: str) -> tuple[dict, list[str]]:
    """칸 하나의 스캔: 모든 쪽이 신고인 name의 것이다. 처음 나온 신고서(바로 앞의 지방소득세 신고서·수정신고서 포함)만
    신고서로, 나머지 쪽은 모두 첨부서류로 둔다. 성명을 못 읽었거나 한 글자 오독이면 신고인 성명으로 고쳐 근거에 적는다."""
    people, _ = plan(infos, [name])  # 쪽 묶음과 성명 고치기는 여러 사람 판정과 같다

    def inside(pages: list[int]) -> list[str]:
        return [f"{no}쪽 상속세 신고서" if infos[no - 1].get("estate") else f"{no}쪽 {infos[no - 1]['law']} 별지 {infos[no - 1]['form']}"
                for no in pages if infos[no - 1]["form"] or infos[no - 1].get("estate")]

    flags = [f"{no}쪽: 상속세 신고서입니다. 첨부서류로 두었습니다(상속세 신고서 사본이면 그대로 두세요)."
             for no, info in enumerate(infos, 1) if info.get("estate")]
    if not people:
        attach = list(range(1, len(infos) + 1))
        flags.insert(0, "신고서 첫 쪽을 찾지 못해 모든 쪽을 첨부서류로 두었습니다. 신고서 쪽이 있으면 쪽 범위를 고치세요.")
        return {"name": name, "report": [], "attach": attach, "evidence": [], "inside": inside(attach)}, flags
    first = people[0]
    report = list(first["report"])
    attach = [no for no in range(1, len(infos) + 1) if no not in report]
    evidence = list(first["evidence"])
    if first["name"] != name:
        if first["name"]:
            flags.append(f"신고서 첫 쪽({first['first_page']}쪽)의 성명 「{first['name']}」이 칸의 신고인 {name}과 다릅니다. "
                         "다른 사람의 스캔이 아닌지 보세요.")
        else:
            evidence.append(f"성명 못 읽음 → 칸의 신고인 「{name}」")
    aliases = first["aliases"] - {name, first["ocr"]}
    if aliases:
        flags.append(f"부표의 양도인 이름 {sorted(aliases)}이 칸의 신고인 {name}과 다릅니다.")
    before = [no for no in attach if no < report[0]]
    if before:
        flags.append(f"{fmt(before)}쪽: 신고서 첫 쪽보다 앞에 있어 첨부서류로 두었습니다. 다른 사람의 쪽이 아닌지 보세요.")
    if len(people) > 1:
        pages = ", ".join(f"{p['first_page']}쪽" for p in people)
        flags.append(f"신고서 첫 쪽이 {len(people)}번 나옵니다({pages}). 처음 신고서만 신고서로 두고 "
                     f"{people[1]['first_page']}쪽부터의 신고서는 첨부서류로 두었습니다. 수정신고에 든 처음 신고서 사본이면 "
                     "그대로 두고, 다른 사람의 신고서면 스캔을 사람별로 나눠 칸마다 넣으세요.")
    if not attach:
        flags.append(f"{name}: 신고서 뒤에 첨부서류 쪽이 없습니다. 이 칸은 첨부서류를 내지 않습니다.")
    return {"name": name, "report": report, "attach": attach, "evidence": evidence, "inside": inside(attach)}, flags


def _close(a: str, b: str) -> bool:
    """같은 길이에 한 글자만 다른 이름(OCR 오독 후보)."""
    return len(a) == len(b) and sum(x == y for x, y in zip(a, b)) >= len(a) - 1


def ranges(pages: list[int]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for p in pages:
        if out and p == out[-1][1] + 1:
            out[-1][1] = p
        else:
            out.append([p, p])
    return [(a, b) for a, b in out]


def fmt(pages: list[int]) -> str:
    return ",".join(f"{a}~{b}" if a != b else str(a) for a, b in ranges(pages)) or "-"


def spec(people: list[dict]) -> str:
    """사람 목록 → 「이름:신고서쪽/첨부쪽;…」(--apply 형식). 성명을 못 읽은 사람은 「?」로 두어 쓰기 전에 고치게 한다."""
    def part(pages: list[int]) -> str:
        return ",".join(f"{a}-{b}" if a != b else str(a) for a, b in ranges(pages))
    return ";".join(f"{p['name'] or '?'}:{part(p['report'])}/{part(p['attach'])}" for p in people)


def parse_spec(text: str) -> list[dict]:
    """「이름:1-3/4-11;이름:12-13/14-16」 → 사람 목록. 첨부 쪽이 없으면 「이름:1-3/」."""
    people = []
    try:
        for part in filter(None, (p.strip() for p in text.split(";"))):
            name, pages = part.split(":")
            report, attach = pages.split("/")
            people.append({"name": name.strip(), "report": expand(report), "attach": expand(attach)})
    except ValueError:
        raise ValueError(f"쪽 범위 형식이 맞지 않습니다: {text} (예: 홍길동:1-3/4-11;김철수:12-13/14-16)") from None
    if not people:
        raise ValueError("쪽 범위가 비어 있습니다.")
    return people


def expand(text: str) -> list[int]:
    pages = []
    for piece in filter(None, (p.strip() for p in text.split(","))):
        a, _, b = piece.partition("-")
        start, end = int(a), int(b or a)
        if end < start:
            raise ValueError(piece)
        pages.extend(range(start, end + 1))
    return pages


def page_print(doc, index: int) -> str:
    """쪽의 이미지·내용 스트림 바이트 해시. 쪽을 옮긴 뒤 원본과 같은지 대조한다."""
    page = doc[index]
    h = hashlib.sha256()
    for item in page.get_images(full=True):
        h.update(doc.extract_image(item[0])["image"])
    h.update(page.read_contents())
    return h.hexdigest()


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def taxpayers(filings: list[Path]) -> dict[str, Path]:
    """양도소득세·증여세 신고 파일의 신고인 성명 → 신고 파일. 다른 세목은 뺀다. 같은 성명이 둘이면 멈춘다
    (나눈 첨부서류를 누구의 신고에 낼지 정할 수 없다)."""
    from .batch import classify, taxpayer_name
    found: dict[str, Path] = {}
    for filing in filings:
        if filing.suffix.lower() != ".01" or classify(filing).tax not in ("양도소득세", "증여세"):
            continue
        name = taxpayer_name(filing)
        if name in found:
            raise ValueError(f"신고인 성명이 {name}인 신고 파일이 둘입니다({found[name].name}, {filing.name}). "
                             "첨부서류를 어느 신고에 낼지 정할 수 없으니 한 건씩 진행하세요.")
        found[name] = filing
    if not found:
        raise ValueError("스캔을 나눌 양도소득세·증여세 신고 파일(.01)이 없습니다. 신고 파일을 함께 넣으세요.")
    return found


def _same(path: Path, prints: list[str]) -> bool:
    try:
        with _pdf().open(path) as doc:
            return [page_print(doc, i) for i in range(doc.page_count)] == prints
    except Exception:  # 열리지 않는 파일은 같은 파일로 보지 않는다
        return False


def _target(folder: Path, stem: str, prints: list[str]) -> tuple[Path, bool]:
    """(쓸 경로, 이미 있는 같은 파일인지). 같은 이름의 다른 파일은 덮어쓰지 않고 (2), (3)…을 붙인다."""
    index = 1
    while True:
        target = folder / (f"{stem}.pdf" if index == 1 else f"{stem} ({index}).pdf")
        if not target.exists():
            return target, False
        if _same(target, prints):
            return target, True
        index += 1


def _save(doc, pages: list[int], target: Path, prints: list[str]) -> None:
    """임시 파일(.part)에 쓰고 대조한 뒤 이름을 바꾼다. 실패하면 임시 파일을 지운다."""
    part = target.with_name(target.name + ".part")
    try:
        new = _pdf().open()
        try:
            for a, b in ranges(pages):
                new.insert_pdf(doc, from_page=a - 1, to_page=b - 1)
            new.save(part)
        finally:
            new.close()
        if not _same(part, prints):
            raise RuntimeError(f"{target.name}: 옮긴 쪽이 원본과 다릅니다. 쓰지 않았습니다.")
        part.rename(target)  # 그사이 같은 이름이 생겼으면(FileExistsError) 덮어쓰지 않고 멈춘다
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def check_spec(people: list[dict], total: int, names) -> None:
    """쪽 범위가 스캔의 모든 쪽을 한 번씩 덮고, 이름마다 한 번씩 신고 파일의 신고인인지 본다. 일괄 신고 창도 쓴다."""
    assigned = sorted(p for person in people for p in person["report"] + person["attach"])
    if assigned != list(range(1, total + 1)):
        raise ValueError(f"쪽 범위가 스캔 {total}쪽을 한 번씩 모두 덮어야 합니다(배정 {len(assigned)}쪽, 빠지거나 겹친 쪽 확인).")
    listed = [person["name"] for person in people]
    for name in listed:
        if name not in names:
            raise ValueError(f"{name}: 넣은 양도소득세·증여세 신고 파일의 신고인이 아닙니다. 쪽 범위의 이름을 고치세요.")
        if listed.count(name) > 1:
            raise ValueError(f"{name}: 쪽 범위에 두 번 나옵니다. 한 사람의 쪽은 한 번에 적으세요.")


def write(doc, people: list[dict], folders: dict[str, Path]) -> list[dict]:
    """사람마다 신고서·첨부서류 PDF를 쓴다. 쪽 배정과 이름을 먼저 모두 확인한 뒤 쓴다."""
    check_spec(people, doc.page_count, folders)
    files = []
    for person in people:
        folder = folders[person["name"]]
        folder.mkdir(parents=True, exist_ok=True)
        for kind in ("신고서", "첨부서류"):
            pages = person["report" if kind == "신고서" else "attach"]
            if not pages:
                continue
            prints = [page_print(doc, p - 1) for p in pages]
            target, reused = _target(folder, f"{person['name']}님_{kind}", prints)
            if not reused:
                _save(doc, pages, target, prints)
            files.append({"name": person["name"], "kind": kind, "path": str(target), "pages": pages, "reused": reused})
    return files


def preview(scan: Path, filings: list[Path], out: Path | None = None, progress=None) -> dict:
    """나누는 안. 쓰지 않는다. lines는 화면에 그대로 보일 줄이다(OCR 원문·주민등록번호 없음).
    progress(읽은 쪽, 전체 쪽)는 10쪽마다 부른다(68쪽 스캔은 OCR에 40초쯤 걸린다)."""
    owners = taxpayers(filings)
    started = time.perf_counter()
    infos = []
    with _pdf().open(scan) as doc:
        total = doc.page_count
        for page in doc:
            infos.append(read_page(page))
            if progress and len(infos) % 10 == 0 and len(infos) < total:
                progress(len(infos), total)
    seconds = time.perf_counter() - started
    if len(owners) == 1:  # 칸 하나: 스캔 전체가 그 신고인의 것이다
        person, flags = plan_one(infos, next(iter(owners)))
        people = [person]
    else:
        people, flags = plan(infos, list(owners))
    lines = [f"{scan.name}: {total}쪽 (OCR {seconds:.1f}초)"]
    rows = []
    for person in people:
        filing = owners.get(person["name"])
        folder = out or (filing.parent if filing else None)
        inside = f"안에 다른 별지: {'; '.join(person['inside'])}" if person["inside"] else "별지 없음(사무소 계산표·증빙)"
        target = f" → {filing.name}에 첨부" if filing and person["attach"] else ""
        lines.append(f"{person['name'] or '?'} 신고서 {fmt(person['report'])}쪽: {'; '.join(person['evidence'])}")
        lines.append(f"{person['name'] or '?'} 첨부서류 {fmt(person['attach'])}쪽: {inside}{target}")
        rows.append({"name": person["name"], "report": person["report"], "attach": person["attach"],
                     "evidence": person["evidence"], "inside": person["inside"],
                     "filing": str(filing) if filing else "", "folder": str(folder) if folder else ""})
    assigned = sum(len(p["report"]) + len(p["attach"]) for p in people)
    lines.append(f"배정 {assigned}쪽 / 원본 {total}쪽")
    lines += [f"확인 필요: {flag}" for flag in flags]
    return {"scan": str(scan), "pages": total, "digest": digest(scan), "people": rows, "flags": flags,
            "names": list(owners), "spec": spec(people), "lines": lines}


def apply(scan: Path, filings: list[Path], chosen: str, expected: str, out: Path | None = None) -> dict:
    """승인한 쪽 범위대로 쓴다. 안을 만든 뒤 스캔이 바뀌었으면 쓰지 않는다."""
    owners = taxpayers(filings)
    if digest(scan) != expected:
        raise RuntimeError("나누는 안을 만든 뒤 스캔 파일이 바뀌었습니다. 다시 진행해 새 안을 확인하세요.")
    people = parse_spec(chosen)
    folders = {name: out or filing.parent for name, filing in owners.items()}
    with _pdf().open(scan) as doc:
        return {"scan": str(scan), "files": write(doc, people, folders)}


def main(argv: list[str]) -> int:
    """마지막 줄에 `RESULT {json}`, 실패는 `ERROR 사유`. 확인 필요가 있는 안은 종료 코드 1."""
    sys.stdout.reconfigure(encoding="utf-8")
    args, values = list(argv), {}
    for flag in ("--out", "--apply", "--digest"):
        if flag in args:
            index = args.index(flag)
            if index + 1 >= len(args):
                print(__doc__)
                return 2
            values[flag] = args[index + 1]
            del args[index:index + 2]
    if len(args) < 2 or Path(args[0]).suffix.lower() != ".pdf" or ("--apply" in values) != ("--digest" in values):
        print(__doc__)
        return 2
    scan, filings = Path(args[0]), [Path(a) for a in args[1:]]
    out = Path(values["--out"]) if "--out" in values else None
    try:
        if "--apply" in values:
            print(f"STEP 스캔 나누기: {scan.name}", flush=True)
            result = apply(scan, filings, values["--apply"], values["--digest"], out)
            for item in result["files"]:
                note = " (같은 파일이 이미 있어 그대로 씀)" if item["reused"] else ""
                print(f"  {item['kind']} {len(item['pages'])}쪽 ← 원본 {fmt(item['pages'])}쪽: {item['path']}{note}",
                      flush=True)
        else:
            print(f"STEP 스캔 나누는 안: {scan.name} (쓰지 않음)", flush=True)
            result = preview(scan, filings, out, lambda done, total: print(f"  {done}/{total}쪽 읽음", flush=True))
            for line in result["lines"]:
                print("  " + line, flush=True)
    except Exception as exc:
        print(f"ERROR {exc}")
        return 1
    print("RESULT " + json.dumps(result, ensure_ascii=False))
    return 1 if result.get("flags") else 0


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("hometax.split", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
