"""로그인 프로필과 분리한 일회용 공개 조회 창."""

from dataclasses import dataclass
from datetime import date
import re
from urllib.parse import urlsplit

import runtime_env
from hometax.browser import MAIN_URL

URL = MAIN_URL + "&tmIdx=43&tm2lIdx=4306000000&tm3lIdx=4306080000"


@dataclass(frozen=True)
class BusinessStatus:
    description: str
    as_of: str
    source: str = URL


def _parse(row: str, expected: str) -> BusinessStatus:
    cells = [part.strip() for part in row.split("\t")]
    if (
        len(cells) != 3
        or cells[0] != expected
        or not cells[1]
        or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", cells[2])
    ):
        raise RuntimeError("조회 결과 행을 확인할 수 없습니다.")
    try:
        date.fromisoformat(cells[2])
    except ValueError:
        raise RuntimeError("조회기준일자를 확인할 수 없습니다.") from None
    return BusinessStatus(cells[1], cells[2])


def _read(page, digits: str) -> BusinessStatus:
    # 2026-12-29 공개 화면. 안내문의 예시나 입력값은 결과로 읽지 않는다.
    field = page.locator('input[title="사업자등록번호"]:visible')
    field.wait_for()
    location = urlsplit(page.url)
    if location.scheme != "https" or location.hostname not in {
        "hometax.go.kr",
        "www.hometax.go.kr",
    }:
        raise RuntimeError("홈택스 공개 화면을 확인할 수 없습니다.")
    page.get_by_text("조회기준일자", exact=True).first.wait_for()
    expected = f"{digits[:3]}-{digits[3:5]}-{digits[5:]}"
    row = page.locator("tr:visible").filter(has_text=expected)
    if row.count():
        raise RuntimeError("조회 전부터 결과가 표시되어 있습니다.")
    field.press_sequentially(digits, delay=80)
    page.get_by_role("button", name="조회", exact=True).click()
    return _parse(row.inner_text(), expected)


def business_status(number: str) -> BusinessStatus:
    if not isinstance(number, str) or not re.fullmatch(
        r"[0-9]{10}|[0-9]{3}-[0-9]{2}-[0-9]{5}", number
    ):
        raise ValueError("사업자등록번호 형식을 확인하세요.")
    if not runtime_env.in_env():
        raise runtime_env.EnvError("전자신고 전용 환경에서 실행하세요.")
    runtime_env.browser_python()
    from playwright.sync_api import sync_playwright
    from submit_guard import playwright_lock

    with sync_playwright() as engine:
        playwright_lock.install()
        browser = engine.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page(accept_downloads=False)
            page.set_default_timeout(25000)
            page.goto(URL, wait_until="domcontentloaded")
            return _read(page, number.replace("-", ""))
        except Exception:
            raise RuntimeError("홈택스 사업자 상태 미확인") from None
        finally:
            browser.close()
