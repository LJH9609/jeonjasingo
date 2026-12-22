"""홈택스 「신고 부속·증빙서류 제출」로 접수된 신고에 첨부서류 PDF를 낸다(2026-10-29 양도소득세 실측).

py -m hometax.attach <세목> <신고파일.01> <첨부.pdf...> [--receipt 접수번호] [--check]

- 접수번호를 주지 않으면 이 도구로 신고할 때 남긴 제출 이력(automation.json)에서 신고 파일로 찾는다.
- 주민등록번호는 신고 파일 01 레코드(9~22바이트)에서 메모리로만 읽어 보안 입력칸에 키로 넣는다.
  화면·기록·명령 인수에 내지 않는다.
- 조회된 행의 접수번호와 주민등록번호 앞 6자리가 맞아야 첨부한다. 부속서류 칸이 이미 「제출내역보기」이거나
  이 도구의 첨부 이력이 있으면 다시 내지 않는다(추가 제출은 사람이 홈택스 제출내역에서 한다).
- --check: 파일을 올려 표에 뜬 것까지 확인하고 제출하지 않고 창을 닫는다.
- 증여세: 증여세 메뉴에서 열면 세목이 증여세로 골라지고 조회 화면 요소가 양도소득세와 같다(2026-10-30 실측,
  조회 결과 행·첨부 창은 미실측). 상속세는 미실측.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import submit_guard

from . import checkpoint, runlog
from . import conversion as c
from .browser import hometax_page

LIMIT = 50 * 1024 * 1024  # 한 번 제출 한도(화면 안내 「50M로 제한」)
LIST = "mf_txppWframe_UTERNAAZ0Z41_wframe_"  # 부속서류 제출 목록 화면(2026-10-29 실측)
POPUP_URL = "UTERNAAZ42"  # 「첨부하기」가 여는 신고 부속서류제출 창
DONE = "부속서류 제출이 완료"  # 제출 뒤 브라우저 알림, 확인하면 창이 닫힌다
_MASK = re.compile(r"\d{6}-?(?:[1-8]\d{6}|\*{7})")  # 화면이 가린 「앞 6자리-*******」도 앞자리를 남기지 않는다(2026-10-30)


def masked(text: str) -> str:
    """조회 줄을 화면·기록에 낼 때 주민등록번호(가려진 것 포함)를 빼고 공백을 정리한다."""
    return " ".join(_MASK.sub("", text).split())


def taxpayer_id(filing: Path) -> str:
    """신고 파일 01 레코드의 납세자 주민등록번호. 양도·증여·상속 파일 모두 9~22바이트다(2026-10-29 대조)."""
    record = next((line for line in filing.read_bytes().splitlines() if line[:2] == b"01"), b"")
    value = record[9:22]
    if not re.fullmatch(rb"\d{6}[1-8]\d{6}", value):
        raise ValueError(f"{filing.name}: 01 레코드에서 주민등록번호를 읽지 못했습니다.")
    return value.decode("ascii")


def receipt_for(filing: Path) -> str:
    entry = checkpoint.read().get("history", {}).get(checkpoint.digest(filing), {})
    if entry.get("status") != "submitted" or not entry.get("receipt_no"):
        raise RuntimeError("이 신고 파일의 접수번호를 제출 이력에서 찾지 못했습니다. --receipt 접수번호로 지정하세요.")
    return entry["receipt_no"]


def check_files(pdfs: list[Path]) -> None:
    if not pdfs:
        raise ValueError("첨부할 PDF를 지정하세요.")
    for pdf in pdfs:
        if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
            raise ValueError(f"PDF 파일이 아닙니다: {pdf}")
    if len({p.name for p in pdfs}) != len(pdfs):
        raise ValueError("같은 이름의 파일은 한 번만 첨부됩니다. 이름을 바꾸세요.")
    total = sum(p.stat().st_size for p in pdfs)
    if total > LIMIT:
        raise ValueError(f"첨부 합계 {total / 1024 / 1024:.1f}MB가 한 번 제출 한도 50MB를 넘습니다. 나눠서 내세요.")


def row_state(text: str, receipt_no: str, front: str) -> str:
    """조회된 행 글자로 상태를 정한다: 'open'(첨부하기), 'done'(제출내역보기). 맞지 않으면 예외."""
    if receipt_no not in text or front + "*" not in text:
        raise RuntimeError("조회된 신고의 접수번호·주민등록번호가 신고 파일과 맞지 않습니다.")
    if "제출내역보기" in text:
        return "done"
    if "첨부하기" in text:
        return "open"
    raise RuntimeError("부속서류 칸에 「첨부하기」가 없습니다. 홈택스 화면을 확인하세요.")


def _attached(state: dict, receipt_no: str) -> str:
    return state.get("attachments", {}).get(receipt_no, {}).get("status", "")


def _mark(state: dict, receipt_no: str, status: str, files: list[Path]) -> None:
    state.setdefault("attachments", {})[receipt_no] = {"status": status, "files": [p.name for p in files]}
    checkpoint.write(state)


def _lookup(page, tax: str, rrn: str, receipt_no: str):
    """부속서류 제출 목록을 주민등록번호로 조회해 접수번호 행을 돌려준다."""
    c._open_menu(page, tax)
    page.get_by_text("신고 부속·증빙서류 제출", exact=True).filter(visible=True).first.click()
    first = page.locator(f"#{LIST}inputResno_1")

    def ready() -> bool:
        c._raise_if_login_page(page)
        return first.is_visible()
    c._wait_until(ready, 30, "부속서류 조회")
    for index, part in ((1, rrn[:6]), (2, rrn[6:])):
        field = page.locator(f"#{LIST}inputResno_{index}")
        field.click()
        field.fill("")
        field.press_sequentially(part, delay=40)  # 뒤 7자리는 보안 입력칸이라 실제 키로 넣는다
    page.locator(f"#{LIST}trigger45_UTERNAAZ41").click()
    # 「조회가 완료되었습니다」 알림이 남으면 다음 조회의 입력칸을 가린다(2026-10-29 실측). 닫고 간다.
    c._wait_until(lambda: c._confirm_notice(page, "조회가 완료되었습니다"), 30, "부속서류 조회")
    row = page.locator(f"[id^='{LIST}'] tbody tr:has-text('{receipt_no}')").filter(visible=True)
    c._wait_until(lambda: row.count() == 1, 15, "접수번호 행")
    return row


def _lookup_after_submit(page, tax: str, rrn: str, receipt_no: str):
    """제출 뒤 다시 조회한다. 이때 로그인 끊김이면 다시 로그인·재시도하지 않고 멈춘다(제출 여부 불명확)."""
    try:
        return _lookup(page, tax, rrn, receipt_no)
    except c.SessionExpired:
        raise RuntimeError("부속서류 제출 뒤 홈택스 로그인이 끊겼습니다. 홈택스 제출내역에서 제출 여부를 확인하세요. "
                           "다시 제출하지 않습니다.") from None


def _main_page(page):
    """남은 첨부 창은 어느 신고에서 열렸는지 모르므로 닫고, 홈택스 본 화면을 쓴다."""
    for old in [p for p in page.context.pages if POPUP_URL in p.url]:
        old.close()
    pages = [p for p in page.context.pages if "index_pp.xml" in p.url]
    return pages[-1] if pages else page


def attach(tax: str, filing: Path, pdfs: list[Path], receipt_no: str | None = None, check: bool = False) -> dict:
    tax = c.tax_name(tax)
    check_files(pdfs)
    rrn = taxpayer_id(filing)
    front = rrn[:6]
    receipt_no = receipt_no or receipt_for(filing)
    with checkpoint.locked():
        state = checkpoint.read()
        if not check and _attached(state, receipt_no) in ("submitting", "submitted"):
            raise RuntimeError("이 신고에는 이 도구로 첨부서류를 냈거나 결과가 불명확합니다. 홈택스 제출내역을 확인하세요.")
        # 첨부서류 제출 버튼을 누르기 전(첫 조회)의 로그인 끊김만 다시 로그인하고 다시 한다.
        return c._with_relogin(lambda: _attach_logged_in(state, tax, rrn, front, receipt_no, pdfs, check))


def _attach_logged_in(state: dict, tax: str, rrn: str, front: str, receipt_no: str, pdfs: list[Path],
                      check: bool) -> dict:
    with hometax_page() as page:
        page = _main_page(page)
        print("STEP 부속서류 조회", flush=True)
        row = _lookup(page, tax, rrn, receipt_no)
        text = row.inner_text()
        print("  " + masked(text), flush=True)
        if row_state(text, receipt_no, front) == "done":
            raise RuntimeError("이 신고에는 이미 부속서류를 냈습니다(제출내역보기). 추가 제출은 홈택스 제출내역에서 하세요.")
        print("STEP 첨부 파일 올리기", flush=True)
        with page.context.expect_page(timeout=30000) as opened:
            row.locator("button:has-text('첨부하기')").click()
        popup = opened.value
        popup.wait_for_load_state()
        c._wait_until(lambda: c._file_frame(popup) is not None, 30, "첨부 파일선택")
        c._file_frame(popup).locator("input[type=file]").first.set_input_files([str(p) for p in pdfs])
        body = lambda: popup.locator("body").inner_text()  # noqa: E731
        c._wait_until(lambda: all(p.name in body() for p in pdfs), 120, "첨부 목록")
        for pdf in pdfs:
            print(f"  첨부: {pdf.name} ({pdf.stat().st_size / 1024 / 1024:.1f}MB)", flush=True)
        if check:
            popup.close()
            return {"receipt_no": receipt_no, "status": "checked", "files": [p.name for p in pdfs]}
        messages: list[str] = []

        def on_dialog(dialog) -> None:  # 제출 결과는 브라우저 알림으로 온다
            messages.append(dialog.message)
            dialog.accept() if DONE in dialog.message else dialog.dismiss()

        popup.on("dialog", on_dialog)
        # 「부속서류 제출하기」도 제출 계열이다. 사용자가 Windows 확인 창에서 「예」를 누를 때만 누른다(2026-12-18).
        details = [f"접수번호: {receipt_no}", *(f"첨부: {p.name}" for p in pdfs)]
        with submit_guard.user_approved("홈택스 「부속서류 제출하기」", details):
            _mark(state, receipt_no, "submitting", pdfs)
            print("STEP 부속서류 제출", flush=True)
            submit_guard.check("부속서류 제출하기")
            popup.locator("input[value='부속서류 제출하기']").first.click()
        def answered() -> bool:
            # 동기 Playwright는 브라우저를 부르는 동안에만 알림 이벤트를 처리한다. sleep만 하며 기다리면
            # 완료 알림이 떠 있는 채 멈춘다(2026-10-30 증여세 실측). 본 화면에서 잠깐 기다려 이벤트를 돌린다.
            page.wait_for_timeout(300)
            return popup.is_closed() or bool(messages)

        c._wait_until(answered, 300, "부속서류 제출 결과")
        if messages and DONE not in messages[-1]:
            raise RuntimeError(f"부속서류 제출 알림: {messages[-1]}")
        # 완료 알림을 확인하면 창이 닫힌다. 목록을 다시 조회해 「제출내역보기」로 바뀌었는지 본다.
        row = _lookup_after_submit(page, tax, rrn, receipt_no)
        if row_state(row.inner_text(), receipt_no, front) != "done":
            raise RuntimeError("제출 뒤에도 「제출내역보기」가 보이지 않습니다. 홈택스 제출내역을 확인하세요.")
        _mark(state, receipt_no, "submitted", pdfs)
        print("부속서류 제출 완료", flush=True)
        return {"receipt_no": receipt_no, "status": "submitted", "files": [p.name for p in pdfs]}


def main(argv: list[str]) -> int:
    """마지막 줄에 `RESULT {json}`, 실패는 `ERROR 사유`."""
    sys.stdout.reconfigure(encoding="utf-8")
    args, receipt_no, check = list(argv), None, False
    if "--check" in args:
        args.remove("--check")
        check = True
    if "--receipt" in args:
        index = args.index("--receipt")
        if index + 1 >= len(args):
            print(__doc__)
            return 2
        receipt_no = args[index + 1]
        del args[index:index + 2]
    if len(args) < 3:
        print(__doc__)
        return 2
    with runlog.recording("attach") as log:
        try:
            result = attach(args[0], Path(args[1]), [Path(a) for a in args[2:]], receipt_no, check)
        except Exception as exc:
            runlog.exception()
            if log is not None:
                print(f"실행 기록: {log}")
            print(f"ERROR {exc}")
            return 1
        print("RESULT " + json.dumps(result, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("hometax.attach", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
