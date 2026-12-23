"""홈택스 파일변환신고(양도소득세·증여세·상속세): 검증 → (사용자 승인) → 제출 → 접수증·납부서 PDF.

2026-10-19 증여세 첫 실제 신고 건으로 확인한 화면 흐름을 옮겼다. 세 세목 모두 「신고/납부 > 세금신고 >
세목」 첫 화면에 같은 「파일변환신고」 카드가 있다(로그아웃 상태로 확인). 카드 다음 화면은 증여세만
실제로 확인했다. 양도소득세는 카드 뒤에 예정·확정 선택이 나오면 신고 파일의 신고구분코드(03 예정,
01 확정)대로 고른다.

  py -m hometax.conversion login <세목>                      # 로그인 후 그 세목의 파일변환신고 화면 열기
  py -m hometax.conversion run <세목> <신고파일> [저장폴더] [--auto-submit]  # 로그인부터 접수증·파일명 변경까지(화면 버튼)
  py -m hometax.conversion prepare <세목> <신고파일>         # 로그인부터 검증·제출 목록까지
  py -m hometax.conversion validate <세목> <신고파일>        # 올리고 검증, 제출 목록 요약을 보여 주고 멈춘다
  py -m hometax.conversion submit <신고파일> <저장폴더>      # 프로그램이 「전자파일 제출하기」를 누른다(명시적 선택)
  py -m hometax.conversion receipt <접수번호> <저장폴더>     # 이미 접수된 건의 접수증(·납부서)만 다시 받기
  py -m hometax.conversion release <신고파일>               # 「제출 여부 확인 필요」 풀기(홈택스에서 미접수를 확인한 뒤에만)

세목은 양도소득세·증여세·상속세(또는 transfer·gift·inheritance).
run은 기본으로 제출 목록에서 멈추고, 사용자가 Chrome에서 「전자파일 제출하기」와 확인 창을 직접 누르기를
기다린다. 접수 완료 화면이 보이면 접수증·납부서를 받고 이름을 바꾼다(2026-12-11 사용자 결정: 올리기·검증·첨부는
자동, 「제출」은 사용자가 직접). `--auto-submit`을 주면 예전처럼 프로그램이 누른다(결정 0011, 2026-10-19).
세액이 있으면 납부서도 받는다(납부서 저장 실패는 접수에 영향 없이 사유만 알린다).
"""
from __future__ import annotations

import json
import re
import sys
import time
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path

import submit_guard
from submit_guard import certificate

from . import checkpoint, credentials, login as login_module, popups, received, runlog
from .amounts import file_amounts, installment
from .browser import MAIN_URL, hometax_page
from .login import login
from .receipt_name import rename_hint, rename_outputs

MENU_URL = ("https://hometax.go.kr/websquare/websquare.html?w2xPath=/ui/pp/index_pp.xml"
            "&tmIdx=04&tm2lIdx=0405000000&tm3lIdx={code}")
# 세목 → (홈택스 「세금신고」 메뉴 코드, 신고 파일 01 레코드 서식코드 앞부분). 메뉴 코드는 2026-10-19
# 홈택스 메뉴 a_0405xx0000에서 읽었다. 상속세 서식코드 G1010(G101000)은 hometax.batch.FORMS·amounts와 같다
# (2026-10-27 실제 상속세 파일의 서식코드, 2026-12-23부터 대조).
TAXES = {
    "양도소득세": ("0405050000", "C1163"),
    "증여세": ("0405060000", "G1015"),
    "상속세": ("0405150000", "G1010"),
}
ALIASES = {"transfer": "양도소득세", "gift": "증여세", "inheritance": "상속세"}


def tax_name(value: str) -> str:
    name = ALIASES.get(value, value)
    if name not in TAXES:
        raise ValueError(f"세목은 {', '.join(TAXES)} 중 하나입니다: {value}")
    return name


def check_file(tax: str, filing: Path) -> None:
    """신고 파일의 서식코드가 고른 세목과 다르면 올리기 전에 멈춘다."""
    if filing.suffix.lower() != ".01":
        raise RuntimeError("홈택스 신고 파일(.01)을 선택하세요. 위택스 Y13 파일은 홈택스로 보내지 않습니다.")
    prefix = TAXES[tax][1]
    form = filing.read_bytes()[2:9].decode("ascii", "replace")
    if prefix and not form.startswith(prefix):
        raise RuntimeError(f"{filing.name}은 {tax} 신고 파일이 아닙니다(서식코드 {form}).")


def transfer_kind(filing: Path) -> str:
    """양도소득세 신고 파일 01 레코드의 신고구분코드(27~28바이트): 03 예정, 01 확정."""
    code = filing.read_bytes()[26:28].decode("ascii", "replace")
    return {"03": "예정신고", "01": "확정신고"}.get(code, "")
_CONFIRM = "input[id$='_wframe_btn_confirm']:visible"


@dataclass
class Pending:
    name: str
    period: str
    form: str
    status: str
    tax_base: int
    payable: int
    computed_tax: int | None = None  # 산출세액(신고 파일 03 레코드에서 읽음, 못 읽으면 None)
    surcharge: int = 0  # 세대생략가산액
    note: str = ""  # 파일과 홈택스 제출 목록의 과세표준이 다를 때 등


def _confirm(page, expected: str, timeout: float = 15.0) -> None:
    """expected 문구가 든 알림의 확인을 누른다. 다른 알림이면 멈춘다."""
    # 확인을 누른 앞 알림이 잠깐 남아 있어 바로 다음 알림으로 착각하지 않도록, 기대한 알림이
    # 뜰 때까지 기다리고 누른 뒤에는 그 알림이 사라질 때까지 기다린다(2026-10-19 실측).
    deadline = time.monotonic() + timeout
    messages: list[str] = []
    while time.monotonic() < deadline:
        messages = popups.visible_messages(page)
        if any(expected in m for m in messages):
            submit_guard.check("확인", expected)  # 제출을 묻는 알림이면 사용자 확인 블록 안에서만 누른다
            box = page.locator(popups._BOX).filter(has_text=expected).last  # 겹치면 위(나중) 알림부터
            box.locator("input[id$='_wframe_btn_confirm']").first.click()
            box.wait_for(state="hidden", timeout=10000)
            return
        time.sleep(0.25)
    raise TimeoutError(f"알림이 뜨지 않았습니다: {expected}" + (f" (떠 있는 알림: {messages})" if messages else ""))


def _visible(page, text: str) -> bool:
    return page.get_by_text(text, exact=False).filter(visible=True).count() > 0


def _wait_gone(page, text: str, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _visible(page, text):
            return
        time.sleep(0.5)
    raise TimeoutError(f"'{text}' 화면이 끝나지 않았습니다.")


def _wait_until(check, timeout: float, what: str, step: float = 0.5) -> None:
    """check()가 참이 될 때까지 기다린다. 고정 대기 대신 조건이 맞는 즉시 다음으로 간다."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(step)
    raise TimeoutError(f"{what} 화면을 기다리다 멈췄습니다({timeout:.0f}초).")


def _settled_count(locator, what: str, timeout: float = 30.0, quiet: int = 2, step: float = 0.5) -> int:
    """줄이 하나 이상 그려지고 quiet번 연달아 같은 수일 때의 줄 수. 줄이 끝내 없으면 TimeoutError."""
    deadline = time.monotonic() + timeout
    last, same = -1, 0
    while time.monotonic() < deadline:
        count = locator.count()
        same = same + 1 if count == last else 0
        last = count
        if count and same >= quiet:
            return count
        time.sleep(step)
    raise TimeoutError(f"{what} 화면을 기다리다 멈췄습니다({timeout:.0f}초).")


def _file_frame(page):
    """RAON K 업로더의 파일 입력이 든 프레임. 화면 전환 중 사라진 프레임은 건너뛴다."""
    for frame in page.frames:
        try:
            if not frame.is_detached() and frame.locator("input[type=file]").count():
                return frame
        except Exception:
            continue
    return None


class SessionExpired(RuntimeError):
    """머리글은 로그인 상태였는데 메뉴를 열자 홈택스가 로그인 화면을 냈다(서버 쪽 세션 만료)."""


def _raise_if_login_page(page) -> None:
    # 2026-11-05 실측: 오래 둔 창은 머리글에 「로그아웃」이 남아 「이미 로그인」으로 보았지만, 메뉴를 열자
    # 로그인 화면이 떠 파일변환신고를 30초 기다리다 멈췄다. 로그인 화면이면 바로 알려 다시 로그인하게 한다.
    if login_module.on_login_page(page):
        raise SessionExpired("홈택스 로그인이 끊겨 있습니다.")


def _open_menu(page, tax: str) -> None:
    """세목 메뉴(신고서 제출 화면)를 연다. 로그인 끊김이면 SessionExpired."""
    page.goto(MENU_URL.format(code=TAXES[tax][0]))
    popups.handle(page)
    _raise_if_login_page(page)


def _open_conversion(page, tax: str, filing: Path | None = None) -> None:
    _open_menu(page, tax)
    page.get_by_text("파일변환신고", exact=True).filter(visible=True).first.click()
    chose = False
    for _ in range(60):
        if _file_frame(page) is not None:
            return
        _raise_if_login_page(page)
        if tax == "양도소득세" and not chose and filing is not None:
            kind = transfer_kind(filing)
            option = page.get_by_text(kind, exact=False).filter(visible=True) if kind else None
            if option is not None and option.count() and option.first.is_visible():
                option.first.click()
                chose = True
        time.sleep(0.5)
    raise TimeoutError(f"{tax} 파일변환신고 화면이 열리지 않았습니다. 홈택스 화면을 확인하세요.")


def _frame_text(frame) -> str:
    try:
        return frame.locator("body").inner_text() if frame is not None else ""
    except Exception:
        return ""


BUSY_NOTICE = "형식검증이 진행중입니다"  # 검증이 돌고 있을 때 파일검증하기를 다시 누르면 뜬다(2026-10-21 실측)
PROGRESS_TEXTS = ("검증 중입니다", "가 진행중입니다")  # 진행 모달 「변환파일 검증 중입니다」, 상태 줄 「[형식검증하기]가 진행중입니다」
DONE_TEXT = "내용검증하기]가 완료"
# 「제출하러 가기」 뒤 확인 창: [확인]은 경고 목록, [취소]는 그대로 제출로 이어진다고 적혀 있다. 어느 쪽도 누르지 않고
# 멈춰 사람이 경고를 보게 한다(2026-10-27 양도소득세 부동산 예정신고 실측).
CONTENT_WARNING_TEXT = "확인이 필요한 (경고/안내) 메시지가 있습니다"
FORMAT_FAIL_TEXT = "내용검증이 가능한 자료가 존재하지 않습니다"  # 형식검증 오류 뒤(2026-10-27 실측)
RERUN_NOTICE = "이미 검증이 완료된 자료"  # 같은 화면에 이전 검증 결과가 있으면 다시 할지 묻는다


def _all_text(page) -> str:
    """본문과 모든 프레임의 글자(진행 모달이 프레임 안에 있어도 보이게)."""
    parts = []
    for frame in page.frames:
        try:
            if not frame.is_detached():
                parts.append(frame.locator("body").inner_text())
        except Exception:
            continue
    return "\n".join(parts)


def _confirm_notice(page, text: str) -> bool:
    """text가 든 알림이 보이면 확인을 누르고 참. WebSquare 알림이 아니어도 보이는 「확인」을 누른다."""
    if any(text in m for m in popups.visible_messages(page)):
        # 같은 알림이 겹쳐 뜨면 위(나중) 알림이 아래 알림의 확인을 가려 .first 클릭이 30초 막힌다(2026-10-23 실측).
        # 누르는 순간 알림이 다시 그려져 요소가 바뀌면 30초 기본 대기에 걸린다(2026-10-23 실측).
        # 짧게 시도하고, 실패하면 호출한 폴링이 다음 차례에 새 알림을 다시 찾는다.
        try:
            page.locator(popups._BOX).filter(has_text=text).last.locator(_CONFIRM).first.click(timeout=3000)
        except Exception:
            if any(text in m for m in popups.visible_messages(page)):
                return False
        return True
    if _visible(page, text):
        button = page.locator("input[value='확인']:visible, button:has-text('확인'):visible").first
        if button.count():
            button.click()
            return True
    return False


def _shows_file(text: str, filing: Path) -> bool:
    """화면에 이 파일 이름이 보이는지. 같은 이름을 다시 올리면 홈택스가 「이름 (1).01」처럼 번호를 붙인다(2026-10-23 실측)."""
    pattern = re.escape(filing.stem) + r"(?: \(\d+\))?" + re.escape(filing.suffix)
    return re.search(pattern, text) is not None


def _in_progress(page) -> bool:
    text = _all_text(page)
    return any(t in text for t in PROGRESS_TEXTS)


def _validation_started(page, filing: Path, before: str = "", busy: list | None = None) -> bool:
    """파일검증하기를 누른 뒤 검증이 돌기 시작했는지: 재검증 알림(확인을 누름), 「형식검증이 진행중」 알림(확인을 누르고
    busy에 표시), 진행 모달·상태 줄, 또는 누르기 전과 달라진 본문(새 완료 결과 포함)이면 참."""
    if _confirm_notice(page, RERUN_NOTICE):
        return True
    if _confirm_notice(page, BUSY_NOTICE):
        if busy is not None:
            busy.append(True)
        return True
    if _in_progress(page):
        if busy is not None:
            busy.append(True)
        return True
    body = page.locator("body").inner_text()
    return body != before


def _validation_finished(page, filing: Path, before: str, started_at: float, observed: list | None = None) -> bool:
    """이 파일의 완료 문구를 확인한다. 예전 완료 결과가 있었다면 새 진행 상태를 관찰해야 한다."""
    busy_notice = _confirm_notice(page, BUSY_NOTICE)
    if busy_notice and observed is not None:
        observed.append(True)
    # 업로드로 본문이 바뀌어 시작으로 판정된 뒤에 재검증 확인 알림이 뜨기도 한다. 여기서 확인을 누르지 않으면
    # 검증이 시작되지 않아 제한시간까지 기다린다(2026-10-23 실측). 누른 순간의 본문과 달라져야 새 결과로 본다.
    if _confirm_notice(page, RERUN_NOTICE):
        if observed is not None:
            observed.append(page.locator("body").inner_text())
        return False
    if _in_progress(page):
        if observed is not None:
            observed.append(True)
        return False
    body = page.locator("body").inner_text()
    # 형식검증 오류면 내용검증 완료 문구가 나오지 않는다. 이 파일의 새 결과일 때 기다리지 않고 멈춘다
    # (2026-10-27 상속세 G101000 옛 파일 실측: 「[형식검증하기]가 완료」 뒤 이 문구).
    if _shows_file(body, filing) and FORMAT_FAIL_TEXT in body:
        old_fail = _shows_file(before, filing) and FORMAT_FAIL_TEXT in before
        if (bool(observed) if old_fail else body != before):
            raise RuntimeError("형식검증 오류: 내용검증할 자료가 없습니다. 홈택스 화면의 형식검증 오류내용을 확인하세요.")
    if not _shows_file(body, filing) or DONE_TEXT not in body:
        return False
    # 다른 파일의 완료 결과가 남아 있어도 예전 결과다. 그 화면에 이 파일 이름만 올라가도 완료로 보면 검증 없이
    # 앞 파일의 제출 목록을 읽는다(2026-10-30 증여세 2건 연속 검증 실측).
    old_result = DONE_TEXT in before
    if observed and all(isinstance(o, str) for o in observed):  # 재검증 확인만 누르고 진행은 못 본 경우
        return body not in observed
    return bool(observed) if old_result else body != before


def _run_validation(page, filing: Path, before: str, finish_timeout: float = 600.0) -> None:
    """「파일검증하기」를 한 번 누르고 검증이 끝날 때까지 기다린다(파일 크기에 따라 오래 걸릴 수 있음).

    검증이 돌고 있을 때 다시 누르면 「전자파일 형식검증이 진행중입니다」 알림이 뜨므로(2026-10-21 실측), 시작을 확인하지
    못했을 때만 한 번 더 누른다. 이전 검증 자료가 남아 있으면 다시 할지 묻는 알림이 뜬다(2026-10-19 실제 신고 건)."""
    busy: list = []
    for attempt in range(2):
        page.get_by_text("파일검증하기", exact=True).filter(visible=True).first.click()
        try:
            _wait_until(lambda: _validation_started(page, filing, before, busy), 20, "파일검증 시작", step=0.3)
            break
        except TimeoutError:
            if attempt:
                raise
    started_at = time.monotonic()
    _wait_until(lambda: _validation_finished(page, filing, before, started_at, busy), finish_timeout, "파일검증 완료", step=1.0)


def _pending_rows(page) -> list[Pending]:
    text = page.locator("body").inner_text()
    # 행마다 "칸 이름\n\n값" 꼴로 나온다. 넓은 창은 그 앞에 칸 이름만 이어진 머리글 줄이 있고, 좁은 창
    # (창 안쪽 너비 784px, 2026-10-27 실측)은 머리글 줄이 없다. 머리글 줄로 본문을 자르면 좁은 창에서
    # 행을 모두 잃어 「제출 목록 화면을 기다리다 멈췄습니다」로 끝났다. 머리글 줄은 칸 이름 뒤에 값이
    # 없어 아래 패턴에 맞지 않으므로 자르지 않는다.
    rows = []
    pattern = re.compile(r"상호\(성명\)\s+([^\n]+)\s+사업자.*?과세년월\s+([^\n]+)\s+.*?신고서종류\s+([^\n]+)\s+신고유형.*?"
                         r"접수여부\s+([^\n]+)\s+과세표준\s+([\d,]+)\s+실제납부할세액\(본세\)\s+([\d,]+)", re.S)
    for m in pattern.finditer(text):
        rows.append(Pending(m[1], m[2], m[3].strip(), m[4],
                            int(m[5].replace(",", "")), int(m[6].replace(",", ""))))
    return rows


PENDING_BUSY_NOTICE = "검증작업이 진행중입니다"  # 화면은 완료인데 서버 처리가 덜 끝났을 때 제출하러 가기에 뜬다(2026-10-23 실측)


WARNING_PREFIX = "경고 확인 필요"  # 일괄 신고가 이 머리말로 실패와 구별한다
_WARNING_DIALOG = "div.w2group"  # 경고 확인 창: 취소·확인·닫기(…_wframe_btn_cancel/confirm/close), 2026-10-27 실측
_WARNING_ROW_BUTTON = "input[id$='_btn_warning']:visible"  # 내용검증(경고/안내) 탭의 납세자별 [경고내역]
_WARNING_GRID = "table[id$='ErrBrkdInqrDVOListDes_body_table']:visible"  # 「신고서 오류내역 조회」 표


def _read_content_warnings(page, timeout: float = 20.0) -> list[str]:
    """경고 확인 창의 [확인](경고 목록 보기)만 누르고 [경고내역] 표에서 「[메시지유형] 항목명: 내용」을 읽는다.

    [취소]는 「그대로 신고서를 제출」로 이어지므로 절대 누르지 않는다. 버튼을 하나로 확정하지 못하거나 읽지
    못하면 빈 목록을 돌려준다(호출한 쪽은 어느 경우든 제출하지 않고 멈춘다)."""
    try:
        dialog = page.locator(_WARNING_DIALOG).filter(has_text=CONTENT_WARNING_TEXT).filter(
            has=page.locator(_CONFIRM)).last
        confirm = dialog.locator(_CONFIRM)
        if confirm.count() != 1 or confirm.first.get_attribute("value") != "확인":
            return []
        confirm.first.click(timeout=3000)
        _wait_until(lambda: page.locator(_WARNING_ROW_BUTTON).count() > 0, timeout, "경고내역 버튼")
        page.locator(_WARNING_ROW_BUTTON).first.click(timeout=3000)
        table: list = []

        def filled() -> bool:  # 표 틀이 먼저 뜨고 행은 나중에 채워진다(2026-10-27 실측)
            if not page.locator(_WARNING_GRID).count():
                return False
            grid = page.locator(_WARNING_GRID).first
            head = grid.evaluate("e => [...e.querySelectorAll('thead th, thead td')].map(c => c.innerText.trim())")
            rows = grid.evaluate("e => [...e.querySelectorAll('tbody tr')].map(r => [...r.querySelectorAll('td')]"
                                 ".map(c => c.innerText.trim()))")
            rows = [row for row in rows if len(row) == len(head) and any(row)]
            table[:] = [head, rows]
            return bool(rows)

        _wait_until(filled, timeout, "경고내역 표")
        head, rows = table
        kind, item, text = (head.index(name) for name in ("메시지유형", "항목명", "내용검증 오류내역"))
        return [f"[{row[kind]}] {row[item]}: {' '.join(row[text].split())}" for row in rows]
    except Exception:
        return []


def _warning_message(warnings: list[str]) -> str:
    detail = " / ".join(warnings) if warnings else "경고 내용을 읽지 못했습니다"
    return (f"{WARNING_PREFIX}: {detail}. 제출하지 않고 멈췄습니다. "
            "Chrome 화면에서 확인한 뒤 제출할지 직접 정하세요.")


def _open_pending(page, attempts: int = 10, timeout: float = 30.0) -> None:
    """「제출하러 가기」를 눌러 제출 목록을 연다. 검증작업 진행중 알림이면 닫고 잠시 뒤 다시 누른다.

    알림이 말하는 [내용검증결과확인] 버튼은 화면에 없다(2026-10-23 실측)."""
    for _ in range(attempts):
        page.get_by_text("제출하러 가기", exact=True).filter(visible=True).first.click()
        busy: list = []

        def ready() -> bool:
            if CONTENT_WARNING_TEXT in _all_text(page):
                raise RuntimeError(_warning_message(_read_content_warnings(page)))
            if _confirm_notice(page, PENDING_BUSY_NOTICE):
                busy.append(True)
                return True
            return bool(_pending_rows(page))

        _wait_until(ready, timeout, "제출 목록")
        if not busy:
            return
        time.sleep(3)
    raise TimeoutError("홈택스가 검증작업 진행중이라며 제출 목록을 열지 않습니다. 잠시 뒤 다시 시도하세요.")


def validate(tax: str, filing: Path) -> list[Pending]:
    check_file(tax, filing)
    with checkpoint.locked(), hometax_page() as page:
        original = checkpoint.digest(filing)
        state = checkpoint.read()
        checkpoint.assert_not_submitted(state, original)
        print("STEP 파일변환신고 화면 열기", flush=True)
        _open_conversion(page, tax, filing)
        # 업로드 목록에 새 파일명이 붙기 전의 검증 결과를 기준으로 삼는다.
        # 선택 파일명이 포함된 본문을 이전 결과로 쓰면 다른 파일의 완료까지
        # 같은 파일의 과거 완료로 오인해 실제 새 검증 후에도 계속 기다린다.
        before = page.locator("body").inner_text()
        frame = _file_frame(page)
        print("STEP 파일 올리기", flush=True)
        frame.locator("input[type=file]").first.set_input_files(str(filing))
        # 업로더 목록에 파일 이름이 보이면 바로 검증한다(최대 10초, 안 보여도 진행).
        try:
            _wait_until(lambda: _shows_file(_frame_text(_file_frame(page)), filing), 10, "파일 목록")
        except TimeoutError:
            pass
        print("STEP 형식·내용 검증", flush=True)
        _run_validation(page, filing, before)
        body = page.locator("body").inner_text()
        if not _shows_file(body, filing) or "내용검증하기]가 완료" not in body:
            raise RuntimeError("검증이 끝나지 않았거나 다른 파일 결과입니다. 화면을 확인하세요.")
        errors = re.search(r"오류 납세자수\s+(\d+).*?오류납세자수\(확인납세자수\)\s+(\d+)", body, re.S)
        if not errors:
            raise RuntimeError("홈택스 검증 오류 건수를 읽지 못했습니다. 화면 구조를 확인하세요.")
        if errors[1] != "0" or errors[2] != "0":
            raise RuntimeError(f"검증 오류: 형식 {errors[1]}명, 내용 {errors[2]}명")
        for _ in range(5):  # 다시 누른 탓에 남은 「형식검증이 진행중」 알림이 버튼을 가리지 않게 모두 닫는다
            if not _confirm_notice(page, BUSY_NOTICE):
                break
            time.sleep(0.3)
        print("STEP 미제출 목록 확인", flush=True)  # 「STEP 제출」과 겹치지 않게(화면이 그 문구로 제출 여부를 본다)
        _open_pending(page)
        rows = _pending_rows(page)
        if len(rows) != 1 or not rows[0].status.startswith("미제출"):
            raise RuntimeError("한 건의 미제출 신고를 확인하지 못했습니다. 자동 제출하지 않습니다.")
        if original != checkpoint.digest(filing):
            raise RuntimeError("검증 도중 원본 신고 파일이 바뀌었습니다. 다시 검증하세요.")
        amounts = file_amounts(tax, filing)
        if len(rows) == 1 and amounts:
            rows[0].computed_tax = amounts["computed_tax"]
            rows[0].surcharge = amounts["surcharge"]
            if amounts["tax_base"] != rows[0].tax_base:
                rows[0].note = (f"신고 파일 과세표준 {amounts['tax_base']:,}원이 홈택스 제출 목록 "
                                f"{rows[0].tax_base:,}원과 다릅니다.")
        checkpoint.remember(state, original, rows[0], page)
        return rows


def _login_or_raise() -> None:
    message = login()
    print(message)
    if not (message.endswith("로그인했습니다.") or message.startswith("이미")):
        raise RuntimeError(message)


def _with_relogin(action):
    """로그인(되어 있으면 그대로) 뒤 action(). 세션이 끊겨 있었으면 한 번만 다시 로그인하고 다시 한다."""
    _login_or_raise()
    try:
        return action()
    except SessionExpired:
        print("STEP 로그인: 끊긴 로그인 다시 하기", flush=True)
        _login_or_raise()
        return action()


def prepare(tax: str, filing: Path) -> list[Pending]:
    """로그인(되어 있으면 그대로) → 파일 올리기 → 검증 → 제출 목록. 제출은 하지 않는다."""
    return _with_relogin(lambda: validate(tax, filing))


def _open_conversion_logged_in(tax: str) -> None:
    def action():
        with hometax_page() as page:
            _open_conversion(page, tax)
    _with_relogin(action)


def submit(filing: Path, out_dir: Path) -> dict[str, str]:
    """validate가 남긴 제출 목록을 제출하고 접수증(세액이 있으면 납부서도) PDF를 out_dir에 저장한다.

    과세표준·세액은 확인하지 않는다(결정 0011, 2026-10-19 사용자 지시). 제출 목록이 이번 파일 한 건의
    미제출 신고인지만 본다.
    """
    with checkpoint.locked(), hometax_page() as page:
        sha256 = checkpoint.digest(filing)
        state = checkpoint.read()
        checkpoint.assert_not_submitted(state, sha256)
        rows = _pending_rows(page)
        if len(rows) != 1 or not rows[0].status.startswith("미제출"):
            raise RuntimeError(f"제출 목록이 한 건의 미제출 신고가 아닙니다: {rows}")
        row = rows[0]
        checkpoint.assert_current(state, sha256, row, page)
        # 프로그램이 제출 단추를 누르는 길은 사용자가 Windows 확인 창에서 「예」를 누를 때만 열린다(2026-12-18).
        details = [f"신고 파일: {filing.name}", f"제출 목록: {row.name} {row.form} 납부할 세액 {row.payable:,}원"]
        with submit_guard.user_approved("홈택스 「전자파일 제출하기」와 확인 창·제출 전자서명", details):
            checkpoint.mark_submitting(state, sha256)
            print("STEP 제출", flush=True)  # 이 뒤에 취소하면 접수됐을 수 있다(화면이 경고한다)
            submit_guard.check("전자파일 제출하기")
            page.get_by_text("전자파일 제출하기", exact=False).filter(visible=True).last.click()
            _confirm(page, "정상 변환된 신고서를 제출합니다")
            if sha256 != checkpoint.digest(filing):
                raise RuntimeError("제출 확인 도중 신고 파일이 바뀌었습니다. 접수 여부를 확인하고 다시 검증하세요.")
            # 증여세는 두 번째 확인이 뜨지만 양도소득세는 첫 확인만으로 접수된다(2026-10-23 실측).
            _wait_until(lambda: _visible(page, "접수 되었습니다") or login_module._cert_password(page) is not None
                        or any("신고서를 제출하시겠습니까" in m for m in popups.visible_messages(page)), 30, "제출 확인")
            if any("신고서를 제출하시겠습니까" in m for m in popups.visible_messages(page)):
                _confirm(page, "신고서를 제출하시겠습니까")
            _wait_receipt(page)
        return _after_accepted(page, filing, state, sha256, row, out_dir)


def _after_accepted(page, filing: Path, state: dict, sha256: str, row, out_dir: Path) -> dict[str, str]:
    """접수 완료 화면에서 접수번호를 읽어 이력에 남기고 접수증(·납부서)을 받는다."""
    found = re.search(r"\d{3}-\d{4}-\d-\d{6,}", page.locator("body").inner_text())
    if found is None:  # 제출 기록은 submitting으로 남아 자동 재제출하지 않는다
        raise RuntimeError("접수 완료 화면에서 접수번호를 읽지 못했습니다. 홈택스 신고내역에서 접수 여부를 확인하고, "
                           "접수됐으면 `py -m hometax.conversion receipt <접수번호> <폴더> <세목>`으로 접수증을 받으세요.")
    receipt_no = found[0]
    print(f"접수번호: {receipt_no}", flush=True)  # 접수증 저장이 실패해도 번호는 남긴다
    checkpoint.mark_submitted(state, sha256, receipt_no)
    page.get_by_text("닫기", exact=True).filter(visible=True).last.click()
    expected = 2 if (installment(filing) or 0) > 0 else None
    return _save_receipts(page, receipt_no, out_dir, bool(row.payable), expected)


COMPARE_STEP, COMPARE_PREFIX = checkpoint.COMPARE_STEP, checkpoint.COMPARE_PREFIX  # 신고 창이 이 줄들을 찾는다
COMPARE_STOP_TAXES = ("양도소득세",)  # 성명이 다르면 멈추는 세목. 증여세·상속세는 처음에는 표시만 한다(2026-12-23)
SAME, DIFFERENT, UNKNOWN = checkpoint.COMPARE_SAME, "다름", "확인 못 함"


_MASKS = "*○〇◯●"  # 화면이 성명 일부를 가릴 때 쓰는 글자(전각 ＊는 아래에서 *가 된다)


def _plain_name(name: str) -> str:
    """견주기 전의 성명: 전각·반각을 맞추고(NFKC), 영문은 소문자로, 띄어쓰기는 뺀다. wetax/workflow.mjs와 같다."""
    return "".join(unicodedata.normalize("NFKC", name).lower().split())


def _name_verdict(file_name: str, screen_name: str) -> tuple[str, str]:
    """(같음·다름·확인 못 함, 사유). 띄어쓰기, 전각·반각, 영문 대소문자 차이는 무시한다. 화면 성명이 비었거나 글자가
    없으면 확인 못 함이다. 화면 성명이 가림표(*·○·＊ 등)로 가려져 있으면 보이는 글자가 다를 때만 다름이고, 같아도
    같음으로 보지 않는다. 「외 1명」처럼 덧붙은 글자는 다름이다."""
    file_name, screen_name = _plain_name(file_name), _plain_name(screen_name)
    if not file_name:
        return UNKNOWN, "신고 파일에서 성명을 읽지 못함"
    if not any(ch.isalnum() for ch in screen_name):
        return UNKNOWN, "화면에서 성명을 읽지 못함"
    if any(ch in _MASKS for ch in screen_name):
        if len(screen_name) == len(file_name) and any(
                shown not in _MASKS and shown != real for shown, real in zip(screen_name, file_name)):
            return DIFFERENT, ""
        return UNKNOWN, "화면의 성명이 가려져 있음"
    return (SAME, "") if file_name == screen_name else (DIFFERENT, "")


def _verdict_text(verdict: str, reason: str) -> str:
    if verdict == SAME:
        return SAME
    if verdict == DIFFERENT:
        return f"★ {DIFFERENT} ★ 제출 단추를 누르기 전에 확인하세요"
    return f"{UNKNOWN}({reason}). Chrome 화면에서 직접 확인하세요"


def compare_with_file(tax: str, filing: Path, row) -> tuple[list[str], str]:
    """신고 파일과 홈택스 제출 목록의 성명·과세표준을 견준 줄들과, 멈춰야 하면 그 사유(아니면 빈 문자열).

    사용자가 「전자파일 제출하기」를 누르기 직전에 보인다(2026-12-23 사용자 승인). 앞 파일의 제출 목록이 화면에 남은
    일이 있었고(2026-10-30), 부부 공동 양도는 금액이 같아 성명만이 구별점이다. 양도소득세는 성명이 다르면 멈춘다.
    증여세·상속세는 표시만 한다(상속세는 신고 파일에서 성명을 읽지 않는다). 과세표준은 달라도 멈추지 않고 표시만
    한다(2026-10-19 사용자 결정). 읽지 못한 값은 「같음」으로 보이지 않는다."""
    owner = _owner(filing)
    screen = (getattr(row, "name", "") or "").strip()
    verdict, reason = _name_verdict(owner, screen)
    if not owner and tax == "상속세":
        reason = "상속세 신고 파일에서는 성명을 읽지 않음"
    lines = [f"{COMPARE_PREFIX}성명: 파일 「{owner or '못 읽음'}」 / 화면 「{screen or '못 읽음'}」 → "
             + _verdict_text(verdict, reason)]
    amounts = file_amounts(tax, filing) if tax in TAXES else None
    if amounts is None:
        base = _verdict_text(UNKNOWN, "신고 파일에서 과세표준을 읽지 못함")
        lines.append(f"{COMPARE_PREFIX}과세표준: 파일 못 읽음 / 화면 {row.tax_base:,}원 → {base}")
    else:
        base = _verdict_text(SAME if amounts["tax_base"] == row.tax_base else DIFFERENT, "")
        lines.append(f"{COMPARE_PREFIX}과세표준: 파일 {amounts['tax_base']:,}원 / 화면 {row.tax_base:,}원 → {base}")
    stop = ""
    if verdict == DIFFERENT and tax in COMPARE_STOP_TAXES:
        stop = (f"신고 파일의 신고인({owner})과 홈택스 제출 목록의 성명({screen})이 다릅니다. 제출하지 않고 멈췄습니다. "
                "Chrome 화면에 다른 신고의 목록이 떠 있을 수 있으니 「전자파일 제출하기」를 누르지 말고, "
                "신고 파일을 확인한 뒤 다시 진행하세요.")
    return lines, stop


def _file_tax(filing: Path) -> str:
    """신고 파일 01 레코드 서식코드로 본 세목. 모르면 빈 문자열."""
    form = filing.read_bytes()[2:9].decode("ascii", "replace")
    return next((name for name, (_, code) in TAXES.items() if code and form.startswith(code)), "")


USER_SUBMIT_WAIT = 30 * 60  # 사용자가 「전자파일 제출하기」를 누르기를 기다리는 시간(초)
USER_SUBMIT_PROMPT = ("Chrome 홈택스 화면에서 제출 목록을 확인하고 「전자파일 제출하기」와 확인 창을 직접 누르세요. "
                      "접수 완료 화면이 보이면 이어서 접수증·납부서를 받습니다.")


def wait_for_user_submit(filing: Path, out_dir: Path, timeout: float = USER_SUBMIT_WAIT,
                         poll: float = 1.0) -> dict[str, str]:
    """validate가 남긴 제출 목록에서 멈추고 사용자가 직접 제출하기를 기다린다. 프로그램은 제출 단추·확인 창·
    인증서 서명창을 누르지 않는다. 「접수 되었습니다」가 보이면 접수증(·납부서)을 받는다.

    기다리는 동안은 이력을 submitting으로 둔다(사용자가 눌렀을 수 있으므로 자동 재제출하지 않는다). 시간이 다 됐는데
    제출 목록에 이번 신고가 그대로 「미제출」이면 누르지 않은 것이므로 이력을 되돌리고 멈춘다."""
    with checkpoint.locked(), hometax_page() as page:
        sha256 = checkpoint.digest(filing)
        state = checkpoint.read()
        checkpoint.assert_not_submitted(state, sha256)
        rows = _pending_rows(page)
        if len(rows) != 1 or not rows[0].status.startswith("미제출"):
            raise RuntimeError(f"제출 목록이 한 건의 미제출 신고가 아닙니다: {rows}")
        row = rows[0]
        checkpoint.assert_current(state, sha256, row, page)
        lines, stop = compare_with_file(_file_tax(filing), filing, row)
        if stop:  # 이력을 submitting으로 남기기 전에 멈춘다. 다른 사람의 제출 목록을 화면에 남겨 두지 않는다
            print(COMPARE_STEP, flush=True)
            print("\n".join(lines), flush=True)
            try:
                page.goto(MAIN_URL)
            except Exception:
                stop += " 화면을 첫 화면으로 옮기지 못했습니다. 제출 목록이 그대로 떠 있을 수 있습니다."
            raise RuntimeError(stop)
        checkpoint.mark_submitting(state, sha256)
        print(COMPARE_STEP, flush=True)
        print("\n".join(lines), flush=True)  # 「STEP 제출 대기」 바로 앞: 사용자가 누르기 전에 본다
        print("STEP 제출 대기(사용자가 직접 제출)", flush=True)  # 「STEP 제출」을 담아 취소 때 화면이 접수 가능성을 알린다
        print(USER_SUBMIT_PROMPT, flush=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if _visible(page, "접수 되었습니다"):
                if sha256 != checkpoint.digest(filing):
                    raise RuntimeError("기다리는 동안 신고 파일이 바뀌었습니다. 접수 여부를 홈택스에서 확인하세요.")
                print("STEP 접수 확인(사용자 제출)", flush=True)
                return _after_accepted(page, filing, state, sha256, row, out_dir)
            if checkpoint.cancel_requested():
                if _give_back_if_untouched(page, state, sha256):
                    raise RuntimeError("취소했습니다. 제출 단추를 누르기 전이라 제출하지 않았습니다. 다시 진행할 수 있습니다.")
                raise checkpoint.NeedsCheck("취소했습니다. " + checkpoint.NEEDS_CHECK_TEXT)
            time.sleep(poll)
        if _give_back_if_untouched(page, state, sha256):
            raise TimeoutError(f"{int(timeout // 60)}분 동안 제출 단추를 누르지 않아 제출하지 않았습니다. 다시 진행할 수 있습니다.")
        raise checkpoint.NeedsCheck(f"{int(timeout // 60)}분 동안 접수 완료 화면을 보지 못했습니다. "
                                    + checkpoint.NEEDS_CHECK_TEXT + " 접수됐으면 "
                                    "`py -m hometax.conversion receipt <접수번호> <폴더> <세목>`으로 접수증을 받습니다.")


def _give_back_if_untouched(page, state: dict, sha256: str) -> bool:
    """사용자가 제출하지 않은 것이 확실할 때만 이력을 되돌리고 True. 모르면 미제출로 적지 않는다(이력은 submitting).

    되돌리는 조건(2026-12-11 검토): 화면 안 알림(확인 창)과 인증서 서명창이 없고, 제출 목록에 이번 신고가 그대로 「미제출」
    한 건이며, 「접수 되었습니다」가 없다. 그다음 화면을 제출 단추가 없는 홈택스 첫 화면으로 옮기고, 옮겨져 제출 단추가
    보이지 않는 것을 확인한 뒤에만 지운다. 되돌린 직후 남은 화면에서 사용자가 제출해 기록과 어긋나는 일을 막는다."""
    try:
        if popups.visible_messages(page) or login_module._cert_password(page) is not None:
            return False  # 사용자가 확인 창·서명창을 누르는 중일 수 있다
        rows = _pending_rows(page)
        if len(rows) != 1 or not rows[0].status.startswith("미제출") or _visible(page, "접수 되었습니다"):
            return False
        page.goto(MAIN_URL)
        if _visible(page, "전자파일 제출하기") or _visible(page, "접수 되었습니다"):
            return False
    except Exception:
        return False
    state.setdefault("history", {}).pop(sha256, None)
    checkpoint.write(state)
    print("제출 목록이 그대로 「미제출」이라 제출하지 않은 것으로 보고, 화면을 첫 화면으로 옮긴 뒤 이력을 되돌렸습니다. "
          "다시 진행할 수 있습니다.", flush=True)
    return True


def _save_receipts(page, receipt_no: str, out_dir: Path, payment: bool | None,
                   expected: int | None = None) -> dict[str, str]:
    """신고내역 조회에서 접수번호 행의 접수증(·납부서) PDF를 저장한다. payment가 None이면 납부서 「보기」가 있을 때만 받는다.
    expected는 받아야 할 납부서 장수다(분납이면 2). 덜 받으면 payment_error에 남긴다."""
    saved = {"receipt_no": receipt_no}
    listed = _filing_history_row(page, receipt_no)
    saved["receipt"] = str(_save_report(page, listed, 0, out_dir / f"{receipt_no}.pdf"))
    if payment is None:
        payment = listed.locator("button:has-text('보기')").count() >= 2
    if payment:
        # 납부서 「보기」는 같은 행의 두 번째 보기 버튼이다(2026-10-19 신고내역 화면 확인).
        # 실패해도 신고는 이미 접수됐으므로 사유만 남긴다.
        # 분납이면 납부서 목록에 납부기한별 두 장이 있다. 모두 받는다(payment, payment_2).
        info: dict = {}
        slip = 0
        try:
            while True:
                key = "payment" if slip == 0 else f"payment_{slip + 1}"
                target = out_dir / f"{receipt_no}_납부서{'' if slip == 0 else f'_{slip + 1}'}.pdf"
                saved[key] = str(_save_report(page, listed, 1, target, slip, info))
                slip += 1
                if slip >= info.get("slips", 1):
                    break
        except Exception as exc:
            saved["payment_error"] = f"납부서 {slip + 1}번째를 받지 못했습니다: {exc}"
        # 납부서 목록이 덜 그려진 채 세면 분납 2회차를 놓치고도 성공으로 끝난다(2026-10-29). 신고 파일 기준으로 맞춘다.
        got = sum(1 for key in saved if key.startswith("payment") and key != "payment_error")
        if expected and got < expected and "payment_error" not in saved:
            saved["payment_error"] = (f"분납이라 납부서가 {expected}장이어야 하는데 {got}장만 받았습니다. "
                                      f"홈택스 신고내역에서 납부서를 확인하세요.")
    return saved


def fetch_receipts(receipt_no: str, out_dir: Path, tax: str = "증여세") -> dict[str, str]:
    """이미 접수된 신고의 접수증(·납부서)만 다시 받는다. 조회만 하므로 로그인 끊김이면 다시 로그인한다."""
    tax = tax_name(tax)

    def action():
        with checkpoint.locked(), hometax_page() as page:
            _open_menu(page, tax)
            return _save_receipts(page, receipt_no, out_dir, None)
    return _with_relogin(action)


def _wait_receipt(page, timeout: float = 60.0) -> None:
    """「접수 되었습니다」를 기다린다. 그사이 인증서 서명창(전자서명)이 뜨면 저장된 비밀번호로 서명한다.

    2026-10-19 증여세 제출에는 서명창이 없었지만, 뜨면 사람 개입 없이 넘어가도록 둔다(최대 2회)."""
    deadline = time.monotonic() + timeout
    signed = 0
    while time.monotonic() < deadline:
        if _visible(page, "접수 되었습니다"):
            return
        if signed < 2 and login_module._cert_password(page) is not None:
            loaded = credentials.load()
            if isinstance(loaded, credentials.HometaxCredentials):
                login_module._sign(
                    page,
                    loaded.cert_password,
                    source_service=loaded.cert_source,
                    vault=loaded.vault,
                    purpose="submit",
                )
            else:
                _, password = loaded
                login_module._sign(page, password, purpose="submit")
            login_module._wait_cert_closed(page)
            signed += 1
            print("STEP 전자서명", flush=True)
        time.sleep(0.5)
    raise TimeoutError("접수 완료 문구가 뜨지 않았습니다. 홈택스 신고내역 조회에서 접수 여부를 확인하세요.")


def _filing_history_row(page, receipt_no: str):
    page.get_by_text("신고내역 조회(접수증·납부서)", exact=True).filter(visible=True).first.click()
    button = page.locator("input[id*='trigger'][value='조회']:visible").first
    button.wait_for(timeout=30000)
    button.click()
    _confirm(page, "조회가 완료되었습니다")
    row = page.locator(f"tr:has-text('{receipt_no}')").first
    row.wait_for(timeout=30000)
    return row


def _report_ready(report) -> bool:
    """ClipReport가 보고서를 다 그렸는지: 진행 표시가 숨고 전체 페이지 수가 찍혀 있어야 「PDF 저장」이 듣는다(2026-10-21 실측)."""
    progress = report.locator("img.report_menu_progress")
    if progress.count() and progress.first.is_visible():
        return False
    total = report.locator("input.report_menu_pageCount_span")
    return bool(total.count()) and total.first.input_value().strip() not in ("", "0")


def _payment_list(page):
    """양도소득세 납부서 「보기」가 여는 화면 안 「납부서 목록」 팝업(2026-10-23 실측). 없으면 None."""
    layer = page.locator("div.w2popup_window:has-text('납부서 목록')").filter(visible=True)
    return layer.first if layer.count() else None


def _open_report(page, row, index: int, slip: int = 0, info: dict | None = None):
    """「보기」를 눌러 ClipReport 창을 연다. 증여세 납부서·접수증은 바로 새 창이 뜨고, 양도소득세 납부서는
    「납부서 목록」 팝업이 먼저 뜬다. 분납이면 목록에 납부기한별로 두 줄이 있어 slip번째 줄을 출력하고,
    info["slips"]에 줄 수를 남긴다(2026-10-23 실측)."""
    before = list(page.context.pages)

    def opened():
        return next((p for p in page.context.pages if p not in before), None)

    row.locator("button:has-text('보기')").nth(index).click()
    _wait_until(lambda: opened() is not None or _payment_list(page) is not None, 30, "보고서 창")
    report = opened()
    if info is not None:
        info["slips"] = 1
    if report is not None:
        return report
    layer = _payment_list(page)
    # 양도소득세 목록은 납부서 이미지, 증여세 목록은 줄마다 「보기」 버튼이다(2026-10-30 증여세 분납 실측).
    slips = layer.locator("img[alt='납부서'], tbody button:has-text('보기')")
    # 목록 틀이 먼저 뜨고 줄은 나중에 그려진다(2026-10-29 실측: 뜬 직후 0줄, 0.5초 뒤 2줄).
    # 뜬 직후에 세면 0줄을 1장으로 보고 분납 2회차 납부서를 놓친다. 줄 수가 잠깐 그대로일 때 센다.
    if info is not None:
        info["slips"] = _settled_count(slips, "납부서 목록 줄")
    with page.context.expect_page(timeout=30000) as popup:
        slips.nth(slip).click()
    report = popup.value
    try:
        layer.locator("input[value='닫기']").first.click(timeout=3000)
    except Exception:
        pass
    return report


def _save_report(page, row, index: int, target: Path, slip: int = 0, info: dict | None = None) -> Path:
    """행의 index번째 「보기」(0 접수증, 1 납부서)가 여는 ClipReport 창에서 PDF를 저장한다."""
    original = target
    suffix = 2
    while target.exists():
        target = original.with_name(f"{original.stem} ({suffix}){original.suffix}")
        suffix += 1
    for stale in page.context.pages:  # 남아 있는 보고서 창이 있으면 「보기」가 그 창을 재사용해 새 창 이벤트가 오지 않는다(2026-10-21)
        if "clipreport" in stale.url:
            stale.close()
    report = _open_report(page, row, index, slip, info)
    report.wait_for_load_state()
    report.on("dialog", lambda d: d.accept())
    # 접수증 창은 「PDF 저장」 버튼, 양도소득세 납부서 창은 「저장」 → 파일형식 선택 창이다(2026-10-23 실측).
    save = report.locator("button[title='PDF 저장'], button[title='저장']").first
    save.wait_for(timeout=30000)
    pick_format = save.get_attribute("title") == "저장"
    try:
        _wait_until(lambda: _report_ready(report), 60, "보고서 그리기")
    except TimeoutError:
        pass  # 그래도 한 번 눌러 본다
    download = None
    for attempt in range(2):  # 다 그려지기 전에 누르면 아무 일도 없어 한 번 더 누른다
        try:
            if pick_format:
                save.click()
                kind = report.locator("select[title='파일형식']").first
                kind.wait_for(timeout=10000)
                pdf = next(o.get_attribute("value") for o in kind.locator("option").all() if "PDF" in o.inner_text())
                kind.select_option(pdf)
                with report.expect_download(timeout=30000) as waiting:
                    report.locator("button.report_view_button:visible").filter(has_text="저장").last.click()
            else:
                with report.expect_download(timeout=30000) as waiting:
                    save.click()
            download = waiting.value
            break
        except Exception:
            if attempt:
                raise
    download.save_as(str(target))
    download.delete()
    report.close()
    return target


def main(argv: list[str]) -> int:
    """마지막 줄에 `RESULT {json}`을 낸다(신고 창이 읽는다). 실패는 `ERROR 사유`."""
    sys.stdout.reconfigure(encoding="utf-8")
    command = argv[0] if argv and argv[0].isalpha() else "help"
    with runlog.recording(command) as log:
        return _main(argv, log)


def _owner(filing: Path) -> str:
    """접수증·납부서 이름의 성명과 견줄 신고인 성명. 읽지 못하는 세목(상속세)은 빈 문자열(성명은 보지 않는다)."""
    from .batch import taxpayer_name
    try:
        return taxpayer_name(filing)
    except (OSError, ValueError):
        return ""


def _main(argv: list[str], log: Path | None) -> int:
    filing, tax = None, ""
    try:
        if len(argv) == 2 and argv[0] == "login":  # 로그인하고 그 세목의 파일변환신고 화면까지 연다
            tax = tax_name(argv[1])
            _open_conversion_logged_in(tax)
            print(f"{tax} 파일변환신고 화면을 열었습니다.")
            print("RESULT {}")
            return 0
        if len(argv) == 3 and argv[0] in ("validate", "prepare"):
            tax, filing = tax_name(argv[1]), Path(argv[2])
            rows = (prepare if argv[0] == "prepare" else validate)(tax, filing)
            for row in rows:
                print(f"{row.name} {row.period} {row.form} {row.status} 과세표준 {row.tax_base:,} 납부세액 {row.payable:,}")
            print("RESULT " + json.dumps({"rows": [asdict(row) for row in rows]}, ensure_ascii=False))
            return 0
        if len(argv) == 2 and argv[0] == "release":  # 사용자가 홈택스에서 확인한 뒤 고른 경우에만(신고 창이 묻는다)
            print(checkpoint.release(checkpoint.digest(Path(argv[1]))))
            print("RESULT {}")
            return 0
        auto_submit = "--auto-submit" in argv  # 명시적으로 고를 때만 프로그램이 제출 단추를 누른다
        argv = [a for a in argv if a != "--auto-submit"]
        cert_checked = False
        if len(argv) in (3, 4) and argv[0] == "run":  # 화면의 「신고 진행」: 로그인부터 파일명 변경까지 한 번에
            tax, filing = tax_name(argv[1]), Path(argv[2])
            out_dir = Path(argv[3]) if len(argv) == 4 else filing.parent  # 저장 폴더를 주지 않으면 신고 파일 폴더
            for row in prepare(tax, filing):
                print(f"{row.name} {row.period} {row.form} 과세표준 {row.tax_base:,} 납부세액 {row.payable:,}", flush=True)
            print(certificate.confirm_before_submit("홈택스"), flush=True)  # 첫 실제 제출 전 인증서 확인(2026-12-18)
            cert_checked = True
            if auto_submit:
                argv = ["submit", str(filing), str(out_dir)]
            else:
                saved = wait_for_user_submit(filing, out_dir)
                argv = ["saved"]
        if len(argv) in (3, 4) and argv[0] == "receipt":  # 이미 접수된 건의 접수증(·납부서)만 다시 받기
            tax = tax_name(argv[3]) if len(argv) == 4 else "증여세"
            saved = fetch_receipts(argv[1], Path(argv[2]), tax)
            argv = ["saved"]
        elif len(argv) == 3 and argv[0] == "submit":
            filing = Path(argv[1])
            if not cert_checked:  # run --auto-submit은 위에서 이미 확인했다
                print(certificate.confirm_before_submit("홈택스"), flush=True)
            form = filing.read_bytes()[2:7].decode("ascii", "replace")
            tax = next((name for name, (_, code) in TAXES.items() if code and form.startswith(code)), "")
            saved = submit(filing, Path(argv[2]))
        if argv[:1] in (["saved"], ["submit"]):
            doubtful: set[str] = set()
            problems = rename_outputs(saved, _owner(filing) if filing is not None else "", doubtful)
            received.record(saved, doubtful)  # 양도석사가 사건에서 열 수 있게 위치를 적는다. 실패해도 결과는 그대로다
            if problems:  # 접수는 끝났다. 완료로 넘기지 않고 빠진 것을 결과에 남긴다(docs/handoff-renamer.md)
                saved["rename_error"] = " / ".join(problems) + " " + rename_hint(tax)
            if "payment_error" in saved:
                print(saved["payment_error"])
            print("RESULT " + json.dumps(saved, ensure_ascii=False))
            return 0
    except credentials.NeedLoginError as exc:
        runlog.exception()
        if log is not None:
            print(f"실행 기록: {log}")
        print(f"NEED_LOGIN {exc.item_ref}")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return credentials.EXIT_NEED_LOGIN
    except submit_guard.SubmitBlocked as exc:  # 제출 계열 잠금·인증서 확인 거절: 누르지 않고 멈췄다
        runlog.exception()
        print(f"SUBMIT_BLOCKED {exc}")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return 1
    except checkpoint.NeedsCheck as exc:
        runlog.exception()
        print(f"{checkpoint.NEEDS_CHECK} 홈택스")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return 1
    except (credentials.AuthBlockedCredentialError, credentials.AuthRejectedError) as exc:
        runlog.exception()
        if log is not None:
            print(f"실행 기록: {log}")
        print(f"AUTH_BLOCKED {exc.item_ref}")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return credentials.EXIT_AUTH_BLOCKED
    except Exception as exc:  # 화면에 사유를 그대로 보인다(비밀 원문은 마스킹)
        runlog.exception()  # 멈춘 줄은 기록 파일의 추적에 남긴다(2026-10-27)
        if log is not None:
            print(f"실행 기록: {log}")
        print(f"ERROR {credentials.mask_text(str(exc))}")
        return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("hometax.conversion", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
