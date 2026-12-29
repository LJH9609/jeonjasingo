"""수임 고객 조회. 실제 로그인 화면 구조는 미확인."""

import json
import os
import re
import stat
import sys
from urllib.parse import urlsplit

import runtime_env
from .browser import MAIN_URL
from .credentials import AuthBlockedCredentialError, AuthRejectedError, NeedLoginError

TITLES = {
    "bookkeeping": "기장대리 수임납세자 조회",
    "filing": "신고대리/법인외부조정 납세자 조회",
}

# 실제 홈택스 열 이름으로 확정한 값이 아니다. 뜻이 분명한 표만 허용한다.
FIELDS = {
    "index": {"순번", "번호"},
    "name": {"상호", "상호(법인명)", "상호(성명)", "성명", "납세자명"},
    "number": {"사업자등록번호"},
    "sector": {"업태"},
    "item": {"종목"},
    "industry_code": {"업종코드"},
    "mandate": {"수임상태"},
}
EMPTY = {"조회된 자료가 없습니다.", "조회 결과가 없습니다."}


class Unverified(Exception):
    """화면 원문이나 조회값을 예외에 넣지 않는다."""


def _number(value):
    if not re.fullmatch(r"[0-9]{10}|[0-9]{3}-[0-9]{2}-[0-9]{5}", value):
        raise Unverified
    return value.replace("-", "")


def _columns(headers):
    labels = [re.sub(r"\s+", "", label) for label in headers]
    columns = {}
    for key, allowed in FIELDS.items():
        matches = [i for i, label in enumerate(labels) if label in allowed]
        if len(matches) > 1:
            raise Unverified
        if matches:
            columns[key] = matches[0]
    if not {"index", "name", "number"} <= columns.keys():
        raise Unverified
    return columns


def _parse(total, headers, rows):
    match = re.fullmatch(r"총\s*(0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)\s*건", total)
    if not match:
        raise Unverified
    count = int(match[1].replace(",", ""))
    columns = _columns(headers)
    if count == 0:
        if len(rows) == 1 and len(rows[0]) == 1 and rows[0][0] in EMPTY:
            return []
        raise Unverified
    if len(rows) != count:
        raise Unverified
    clients = []
    seen = set()
    for index, cells in enumerate(rows, 1):
        if len(cells) != len(headers):
            raise Unverified
        row = {key: cells[i].strip() for key, i in columns.items()}
        if row.pop("index") != str(index) or not row["name"]:
            raise Unverified
        # 개인 고객의 빈 번호는 그대로 둔다. 가린 번호로 사업자를 짐작하지 않는다.
        if row["number"]:
            row["number"] = _number(row["number"])
            if row["number"] in seen:
                raise Unverified
            seen.add(row["number"])
        if row.get("industry_code") and not re.fullmatch(r"[0-9]{6}", row["industry_code"]):
            raise Unverified
        if any(len(re.sub(r"\D", "", value)) >= 13 for value in row.values()):
            raise Unverified
        clients.append(row)
    return clients


def _home(page):
    url = urlsplit(page.url)
    return url.scheme == "https" and url.netloc in {"www.hometax.go.kr", "hometax.go.kr"}


def _snapshot(page, title):
    # 보이는 표만 읽는다. 전체 본문, 숨은 값, 요청·응답은 읽지 않는다.
    if (
        not _home(page)
        or page.locator(
            "[role=dialog]:visible, [role=alert]:visible, [aria-busy=true]:visible, dialog:visible"
        ).count()
    ):
        raise Unverified
    main = page.get_by_role("main")
    if main.count() != 1 or main.get_by_role("heading", name=title, exact=True).count() != 1:
        raise Unverified
    table = main.locator("table:visible")
    if table.count() != 1:
        raise Unverified
    total = main.get_by_text(re.compile(r"^총\s*[0-9,]+\s*건$")).filter(visible=True)
    if total.count() != 1:
        raise Unverified
    headers = table.locator(":scope > thead > tr:visible > th:visible").all_inner_texts()
    columns = _columns(headers)
    # 표에서 허용한 열만 가져온다. 다른 열(주민번호 등)은 읽지 않는다.
    rows = table.locator(":scope > tbody > tr:visible").evaluate_all(
        """(rows, {selected, headers, empty}) => rows.map(row => {
            const table = row.closest('table');
            if (table.tHead?.rows.length !== 1) return [];
            const labels = Array.from(table.tHead.rows[0].cells);
            const cells = Array.from(row.cells);
            const visible = c => c.getClientRects().length &&
                getComputedStyle(c).visibility === 'visible';
            if (labels.length !== headers.length || labels.some((c, i) =>
                !visible(c) || c.colSpan !== 1 || c.innerText !== headers[i])) return [];
            if (cells.length === 1 && visible(cells[0])) {
                const message = cells[0].innerText.trim();
                return empty.includes(message) ? [message] : [];
            }
            if (cells.length !== headers.length || cells.some(c =>
                !visible(c) || c.colSpan !== 1 || c.rowSpan !== 1)) return [];
            return cells.map((cell, i) => selected.includes(i) ? cell.innerText.trim() : '');
        })""",
        {"selected": list(columns.values()), "headers": headers, "empty": list(EMPTY)},
    )
    return _parse(total.inner_text(timeout=2000).strip(), headers, rows)


def _read(browser, scope):
    from .login import wait_header

    pages = [p for context in browser.contexts for p in context.pages if _home(p)]
    if len(pages) != 1:
        raise Unverified
    page = pages[0]
    if wait_header(page) != "in":
        raise Unverified
    first = _snapshot(page, TITLES[scope])
    if wait_header(page) != "in" or first != _snapshot(page, TITLES[scope]):
        raise Unverified
    return first


def _navigate(page, scope):
    title = TITLES[scope]
    menu = page.get_by_text(title, exact=True).filter(visible=True)
    if not menu.count():
        page.get_by_text("전체메뉴", exact=True).filter(visible=True).click()
    if not _home(page):
        raise Unverified
    menu.click()
    main = page.get_by_role("main")
    main.get_by_role("heading", name=title, exact=True).wait_for()
    if not _home(page) or page.locator('[role=dialog]:visible, [role=alert]:visible').count():
        raise Unverified
    # 조회 전부터 있던 행을 새 결과로 내보내지 않는다.
    rows = main.locator("table:visible > tbody > tr:visible")
    previous = rows.element_handles()
    main.get_by_role("button", name="조회", exact=True).click()
    for row in previous:
        page.wait_for_function("row => !row.isConnected", arg=row)
    rows.first.wait_for()


def _current(scope):
    if not runtime_env.in_env() or os.getenv("DEBUG") or os.getenv("PWDEBUG"):
        raise Unverified
    runtime_env.browser_python()
    from contextlib import redirect_stdout
    from playwright.sync_api import sync_playwright
    from submit_guard import playwright_lock
    from .login import login, wait_header

    with sync_playwright() as engine:
        playwright_lock.install()
        browser = engine.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page(accept_downloads=False)
            page.set_default_timeout(20000)
            page.goto(MAIN_URL, wait_until="domcontentloaded")
            if not _home(page):
                raise Unverified
            with open(os.devnull, "w") as sink, redirect_stdout(sink):
                result = login(lookup_page=page)
            if result not in ("로그인했습니다.", "이미 로그인되어 있습니다.") or wait_header(page) != "in":
                raise Unverified
            _navigate(page, scope)
            return _read(browser, scope)
        finally:
            browser.close()


def lookup(request):
    if not isinstance(request, dict) or request.get("scope") not in tuple(TITLES):
        return {"status": "invalid_input"}
    business = request.get("operation") == "client_business"
    keys = {"scope", "operation"}
    if business:
        keys.add("number")
        try:
            number = _number(request.get("number"))
        except TypeError, Unverified:
            return {"status": "invalid_input"}
    elif request.get("operation") != "clients":
        return {"status": "invalid_input"}
    if set(request) != keys:
        return {"status": "invalid_input"}
    scope = request["scope"]
    try:
        rows = _current(scope)
    except NeedLoginError:
        return {"status": "need_login"}
    except (AuthBlockedCredentialError, AuthRejectedError):
        return {"status": "auth_blocked"}
    except Exception:
        return {"status": "unverified"}
    response = {"scope": scope, "source": TITLES[scope], "experimental": True}
    if business:
        for row in rows:
            if row["number"] == number:
                return dict(response, status="ok", result=row)
        return dict(response, status="not_in_view")
    return dict(response, status="ok" if rows else "empty", result=rows)


def main():
    # 결과가 콘솔이나 일반 파일에 남지 않도록 호출 프로그램의 파이프만 허용한다.
    if not all(stat.S_ISFIFO(os.fstat(s.fileno()).st_mode) for s in (sys.stdin, sys.stdout)):
        return 1
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except ValueError:
        response = {"status": "invalid_input"}
    else:
        if request != {"operation": "select_clients"}:
            response = {"status": "invalid_input"}
        else:
            from submit_ui.clients import select_clients

            response = select_clients()
    print(json.dumps(response))
    return 0 if response["status"] in {"selected", "cancelled"} else 1


if __name__ == "__main__":
    sys.exit(main())
