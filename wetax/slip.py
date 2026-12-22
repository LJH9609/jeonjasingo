"""위택스 양도소득분 신고내역에서 개인지방소득세 납부서 PDF를 받는다(신고서는 받지 않는다).

py -m wetax.slip <신고파일.Y13> [저장폴더] [--wait 분]

제출 직후의 납부서에는 가상계좌가 비어 있다. 관할자치단체 부과처리(위택스 안내 5~10분)가 끝나야 찍히므로
가상계좌가 보일 때까지 기다렸다 받는다. 홈택스와 함께 신고하면 위택스를 먼저 제출하고 홈택스를 신고한 뒤
받는다(2026-10-23 사용자 지시).

OZ 뷰어의 「저장(PDF)」은 자동화 Chrome에서 끝나지 않았다. 「인쇄」가 서버에서 만드는 PDF 요청을 같은
페이지에서 다시 보내 PDF 바이트를 받는다(2026-10-23 실측).
"""
from __future__ import annotations

import base64
import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import browser as wetax_browser
from . import login as wetax_login
from .conversion import work_dir
from .filing import check_file

HISTORY_URL = "https://www.wetax.go.kr/etr/lit/b0703/B070302M01.do"
_REFETCH = """async ([url, type, body]) => {
  const bytes = Uint8Array.from(atob(body), c => c.charCodeAt(0));
  const res = await fetch(url, {method: "POST", headers: {"Content-Type": type}, body: bytes, credentials: "include"});
  const buf = new Uint8Array(await res.arrayBuffer());
  let text = "";
  for (let i = 0; i < buf.length; i += 0x8000) text += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
  return [res.status, res.headers.get("content-type") || "", btoa(text)];
}"""


class NotReady(RuntimeError):
    """가상계좌가 아직 찍히지 않은 납부서."""


def submitted_row(sha256: str) -> dict:
    """runtime.mjs가 남긴 제출 기록에서 이 파일의 신고 행을 찾는다. 제출 완료가 아니면 받지 않는다."""
    state = json.loads((work_dir() / "chrome-session.json").read_text(encoding="utf-8"))
    entry = state.get("history", {}).get(sha256) or {}
    if entry.get("status") != "submitted" or len(entry.get("rows") or []) != 1:
        raise RuntimeError("이 파일의 위택스 제출 완료 기록이 없습니다. 신고내역에서 접수 여부를 확인하세요.")
    # runtime.mjs는 UTC로 남긴다. 신고내역의 신고일자는 한국 날짜다.
    filed = datetime.fromisoformat(entry["at"].replace("Z", "+00:00")) + timedelta(hours=9)
    return entry["rows"][0] | {"filed_on": filed.date().isoformat()}


def has_virtual_account(pdf: bytes) -> bool:
    from io import BytesIO

    from pypdf import PdfReader
    text = re.sub(r"\s+", "", "".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf)).pages))
    # 가상계좌 안내 문구 뒤에 은행명과 계좌번호가 찍혀야 한다(비어 있으면 은행명만 있거나 번호가 없다).
    tail = text.split("가상계좌", 1)[-1] if "가상계좌" in text else ""
    return bool(re.search(r"(은행|농협|수협)\d{2,6}-\d{2,6}-\d{3,}", tail))


def _history_row(page, row: dict):
    """오늘 신고한 이 납세자·금액·납기의 「신고완료」 행이 정확히 한 개일 때만 쓴다. 다른 고객 행은 건드리지 않는다."""
    page.goto(HISTORY_URL)
    page.wait_for_load_state()
    rows = page.locator("tr:not(:has(tr))")
    for text in (row["name"], row["filed_on"], f"{row['payable']:,}", row["due_date"], "신고완료"):
        rows = rows.filter(has_text=text)
    rows.first.wait_for(timeout=30000)
    if rows.count() != 1:
        raise RuntimeError(f"위택스 신고내역에서 이 신고를 한 건으로 찾지 못했습니다({rows.count()}건).")
    return rows.first


def _report_id(page, listed) -> str:
    anchor = listed.locator("a[data-tooltip-content]").first
    tip = anchor.get_attribute("data-tooltip-content")
    anchor.click()  # 신고서·납부서 버튼은 「출력물 보기」를 눌러야 채워진다(2026-10-23 실측)
    page.wait_for_function("s => (document.querySelector(s)?.innerHTML || '').includes('openReport')", arg=tip,
                           timeout=30000)
    html = page.locator(tip).first.inner_html()
    found = re.findall(r"openReport\('(\d+)','Y'\)", html)
    if len(found) != 1:
        raise RuntimeError("위택스 납부서 출력 버튼을 찾지 못했습니다.")
    return found[0]


def _slip_pdf(page, report_id: str) -> bytes:
    for stale in page.context.pages:  # 남은 뷰어 창이 있으면 그 창이 재사용돼 새 창 이벤트가 오지 않는다
        if "ozhJsonviewers" in stale.url:
            stale.close()
    with page.context.expect_page(timeout=30000) as opened:
        page.evaluate(f"openReport('{report_id}','Y')")
    viewer = opened.value
    try:
        requests = []
        viewer.on("request", lambda r: requests.append(r) if "requestServerPrint" in r.url and r.method == "POST" else None)
        viewer.wait_for_load_state()
        viewer.locator("input.btnPRINT").wait_for(timeout=30000)
        # 보고서를 다 그리기 전에 누르면 인쇄 범위가 비어 있을 수 있다.
        viewer.wait_for_function("() => /\\d+\\s*\\/\\s*[1-9]/.test(document.body.innerText)", timeout=30000)
        viewer.locator("input.btnPRINT").click()
        viewer.locator(".ui-dialog:visible").filter(has_text="인쇄 범위").get_by_role("button", name="확인").click()
        deadline = time.monotonic() + 60
        while not requests and time.monotonic() < deadline:
            viewer.wait_for_timeout(300)
        if not requests:
            raise RuntimeError("위택스 납부서 인쇄 요청을 확인하지 못했습니다.")
        request = requests[0]
        status, kind, body = viewer.evaluate(_REFETCH, [request.url, request.headers.get("content-type", ""),
                                                        base64.b64encode(request.post_data_buffer).decode()])
        pdf = base64.b64decode(body)
        if status != 200 or "pdf" not in kind or not pdf.startswith(b"%PDF"):
            raise RuntimeError("위택스 납부서 PDF를 받지 못했습니다.")
        return pdf
    finally:
        viewer.close()


def fetch(filing: Path, out_dir: Path, wait_minutes: float = 15, interval: float = 60) -> Path:
    """가상계좌가 찍힌 납부서를 받아 이름을 바꾼다. wait_minutes 안에 찍히지 않으면 NotReady."""
    source = check_file(filing)
    row = submitted_row(source.sha256)
    deadline = time.monotonic() + wait_minutes * 60
    with wetax_browser.wetax_page() as page:
        page.goto(HISTORY_URL)
        page.wait_for_load_state()
        if not wetax_login.is_logged_in(page):
            secret = wetax_login.load()
            wetax_login.login_page(page, secret)
        while True:
            pdf = _slip_pdf(page, _report_id(page, _history_row(page, row)))
            if has_virtual_account(pdf):
                break
            if time.monotonic() >= deadline:
                raise NotReady("납부서에 가상계좌가 아직 없습니다. 부과처리 뒤 다시 받으세요.")
            print("STEP 가상계좌 대기", flush=True)
            time.sleep(interval)
    target = out_dir / f"위택스_{source.sha256[:12]}_납부서.pdf"
    suffix = 2
    while target.exists():
        target = out_dir / f"위택스_{source.sha256[:12]}_납부서 ({suffix}).pdf"
        suffix += 1
    target.write_bytes(pdf)
    return target


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    raw_argv = list(argv)
    wait = 15.0
    if "--wait" in argv:
        index = argv.index("--wait")
        wait = float(argv[index + 1])
        argv = argv[:index] + argv[index + 2:]
    if len(argv) not in (1, 2):
        print(__doc__)
        return 2
    reexec_code = wetax_browser.reexec_if_needed(
        "wetax.slip", raw_argv, require_playwright=True, extra_modules=("pypdf",)
    )
    if reexec_code is not None:
        return reexec_code
    filing = Path(argv[0])
    try:
        saved = fetch(filing, Path(argv[1]) if len(argv) == 2 else filing.parent, wait)
    except wetax_login.NeedLoginError as exc:
        print(f"NEED_LOGIN {exc.item_ref}")
        print(f"ERROR {wetax_login._mask_text(str(exc))}")
        return wetax_login.EXIT_NEED_LOGIN
    except (wetax_login.AuthBlockedCredentialError, wetax_login.AuthRejectedError) as exc:
        print(f"AUTH_BLOCKED {exc.item_ref}")
        print(f"ERROR {wetax_login._mask_text(str(exc))}")
        return wetax_login.EXIT_AUTH_BLOCKED
    except NotReady as exc:
        print(f"ERROR {exc}")
        print("RESULT " + json.dumps({"status": "not_ready"}, ensure_ascii=False))
        return 1
    except Exception as exc:
        print(f"ERROR {wetax_login._mask_text(str(exc))}")
        return 1
    from hometax.batch import taxpayer_name
    from hometax.receipt_name import rename_hint, rename_outputs

    result = {"status": "saved", "payment": str(saved)}
    try:
        owner = taxpayer_name(filing)
    except (OSError, ValueError):
        owner = ""
    problems = rename_outputs(result, owner)
    if problems:  # 납부서는 받았다. 완료로 넘기지 않고 빠진 것을 남긴다(docs/handoff-renamer.md)
        result["rename_error"] = " / ".join(problems) + " " + rename_hint("지방소득세")
    print("RESULT " + json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("wetax.slip", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
