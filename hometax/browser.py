"""홈택스 전용 Chrome을 띄우고 Playwright로 붙는다.

전용 프로필을 써서 평소 Chrome과 섞이지 않게 하고, 원격 디버깅 포트로 붙었다 떨어져도
창과 로그인 상태는 남는다. 다음 단계 스크립트는 같은 포트로 다시 붙는다.
"""
from __future__ import annotations

import os
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

PORT = 9333
PROFILE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "yangdoseoksa" / "hometax-chrome"
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
MAIN_URL = "https://hometax.go.kr/websquare/websquare.html?w2xPath=/ui/pp/index_pp.xml"


def _alive() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=1):
            return True
    except OSError:
        return False


def ensure_chrome() -> None:
    if _alive():
        return
    if not CHROME.exists():
        raise FileNotFoundError(f"Chrome을 찾지 못했습니다: {CHROME}")
    PROFILE.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([str(CHROME), f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
                      "--no-first-run", "--no-default-browser-check", MAIN_URL],
                     # 표준 입출력을 물려주면 신고 창(QProcess)이 Chrome이 닫힐 때까지 명령이
                     # 끝나지 않은 것으로 보고 버튼을 잠근다(2026-10-19 실측).
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if _alive():
            return
        time.sleep(0.5)
    raise TimeoutError("홈택스 전용 Chrome이 뜨지 않았습니다.")


@contextmanager
def hometax_page():
    """전용 Chrome의 홈택스 탭(없으면 새 탭)을 돌려준다. 끝나도 창은 닫지 않는다."""
    from playwright.sync_api import sync_playwright

    ensure_chrome()
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
        context = browser.contexts[0]
        # 접수증 창(sesw.hometax.go.kr/serp/clipreport.do)은 홈택스 본 화면이 아니므로 뺀다(2026-10-21).
        pages = [pg for pg in context.pages if "hometax.go.kr" in pg.url and "clipreport" not in pg.url]
        page = pages[-1] if pages else context.new_page()
        if "hometax.go.kr" not in page.url:
            page.goto(MAIN_URL)
        yield page
