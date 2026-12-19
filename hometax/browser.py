"""홈택스 전용 Chrome을 띄우고 Playwright로 붙는다.

전용 프로필을 써서 평소 Chrome과 섞이지 않게 하고, 원격 디버깅 포트로 붙었다 떨어져도
창과 로그인 상태는 남는다. 다음 단계 스크립트는 같은 포트로 다시 붙는다.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import subprocess
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

PORT = 9333
PROFILE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "yangdoseoksa" / "hometax-chrome"
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
MAIN_URL = "https://hometax.go.kr/websquare/websquare.html?w2xPath=/ui/pp/index_pp.xml"
# 붙을 때 응답 없는 탭이 있으면 Playwright 연결이 그 탭을 기다리며 멈춘다(기본 180초).
# 처음 연결은 짧게 기다리고, 넘기면 멈춘 빈 탭을 새 탭으로 바꾼 뒤 한 번 더 붙는다(2026-12-12).
# 정상 연결도 PC가 바쁘면 8초쯤 걸려(2026-12-12 검토 실측) 처음 대기는 25초로 둔다.
FIRST_CONNECT_MS = 25_000
RETRY_CONNECT_MS = 60_000
PROBE_SECONDS = 3.0
NEW_TAB_SECONDS = 15.0
STUCK_MESSAGE = (
    "{name} 전용 Chrome 탭이 응답하지 않습니다. 전용 Chrome 창에 뜬 안내·권한 창"
    "(확장 프로그램 안내, 알림 권한 등)이나 확인 창을 직접 처리한 뒤 다시 실행하세요. "
    "PC가 바쁘면 잠시 뒤 다시 실행하세요. "
    "그래도 같으면 전용 Chrome 창을 모두 닫고 다시 실행하세요."
)


class ChromeUnresponsive(RuntimeError):
    """전용 Chrome의 탭이 응답하지 않아 붙지 못했다."""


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


def _devtools(port: int, path: str, method: str = "GET", timeout: float = 5) -> bytes:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _page_targets(port: int) -> list[dict]:
    return [t for t in json.loads(_devtools(port, "/json/list")) if t.get("type") == "page"]


def _open_tab(port: int, url: str) -> dict:
    # Chrome 111부터 /json/new 는 PUT만 받는다.
    return json.loads(_devtools(port, "/json/new?" + urllib.parse.quote(url, safe=":/?=&"), method="PUT"))


def _is_blank(target: dict) -> bool:
    """이번 고장처럼 아무 화면도 뜨지 않은 탭(제목 없음, about:blank)인가."""
    return not str(target.get("title", "")).strip() or target.get("url", "") in ("", "about:blank")


def _close_tab(port: int, target_id: str) -> None:
    try:
        _devtools(port, f"/json/close/{target_id}")
    except OSError:
        pass


def _recv_exact(sock: socket.socket, buf: bytearray, size: int) -> bytes:
    while len(buf) < size:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("devtools 연결이 끊겼습니다.")
        buf += chunk
    data = bytes(buf[:size])
    del buf[:size]
    return data


def _read_frame(sock: socket.socket, buf: bytearray) -> tuple[int, bytes]:
    first, second = _recv_exact(sock, buf, 2)
    size = second & 0x7F
    if size == 126:
        size = struct.unpack(">H", _recv_exact(sock, buf, 2))[0]
    elif size == 127:
        size = struct.unpack(">Q", _recv_exact(sock, buf, 8))[0]
    mask = _recv_exact(sock, buf, 4) if second & 0x80 else b""
    data = _recv_exact(sock, buf, size)
    if mask:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return first & 0x0F, data


def _send_text(sock: socket.socket, text: str) -> None:
    data = text.encode("utf-8")
    mask = os.urandom(4)
    size = len(data)
    if size < 126:
        head = struct.pack(">BB", 0x81, 0x80 | size)
    elif size < 1 << 16:
        head = struct.pack(">BBH", 0x81, 0x80 | 126, size)
    else:
        head = struct.pack(">BBQ", 0x81, 0x80 | 127, size)
    sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


def _responds(ws_url: str, timeout: float = PROBE_SECONDS) -> bool:
    """탭의 devtools 주소로 `1`을 계산시켜 timeout 초 안에 답이 오는지 본다.

    표준 라이브러리만 쓴다(시스템 Python에 웹소켓 패키지를 더 깔지 않는다).
    """
    parts = urllib.parse.urlsplit(ws_url)
    deadline = time.monotonic() + timeout
    try:
        with socket.create_connection((parts.hostname, parts.port or 80), timeout=timeout) as sock:
            key = base64.b64encode(os.urandom(16)).decode()
            sock.sendall((f"GET {parts.path} HTTP/1.1\r\nHost: {parts.netloc}\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                          ).encode())
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    return False
                buf += chunk
            head, _, rest = bytes(buf).partition(b"\r\n\r\n")
            if not head.startswith((b"HTTP/1.1 101", b"HTTP/1.0 101")):
                return False
            buf = bytearray(rest)
            _send_text(sock, json.dumps({"id": 1, "method": "Runtime.evaluate",
                                         "params": {"expression": "1", "returnByValue": True}}))
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                sock.settimeout(remaining)
                opcode, data = _read_frame(sock, buf)
                if opcode == 0x8:
                    return False
                if opcode == 0x1 and json.loads(data).get("id") == 1:
                    return True
    except (OSError, ValueError):
        return False


def _replace_stuck_tabs(port: int, home_url: str, name: str) -> None:
    """연결이 시간 초과일 때 빈 탭(제목 없음, about:blank)을 home_url 새 탭으로 바꾼다.

    화면이 뜬 탭(제목 있음)이 답하지 않으면 확인 창이 떠 있거나 PC가 바빠 늦을 뿐일 수 있어
    (2026-12-12 검토 실측) 어떤 탭도 닫지 않고 ChromeUnresponsive로 끝낸다.
    빈 탭은 응답 확인 없이 바꾼다. 멈춘 빈 탭이 `1` 계산에는 가끔 답하면서도 Playwright 연결을
    막았고(2026-12-12 실측, 앞으로 가져와도 같음), 빈 탭은 닫아도 잃을 화면이 없다.
    새 탭도 응답하지 않으면 ChromeUnresponsive.
    """
    message = STUCK_MESSAGE.format(name=name)
    try:
        targets = _page_targets(port)
        if any(not _is_blank(t) and not _responds(t.get("webSocketDebuggerUrl", "")) for t in targets):
            raise ChromeUnresponsive(message)
        stuck = [t for t in targets if _is_blank(t)]
        if not stuck:
            return
        # 멈춘 탭이 창의 마지막 탭이면 닫을 때 창이 함께 닫히므로 새 탭을 먼저 연다.
        fresh = _open_tab(port, home_url)
    except (OSError, ValueError) as exc:
        raise ChromeUnresponsive(message) from exc
    deadline = time.monotonic() + NEW_TAB_SECONDS
    while not _responds(fresh.get("webSocketDebuggerUrl", "")):
        if time.monotonic() >= deadline:
            _close_tab(port, fresh.get("id", ""))
            raise ChromeUnresponsive(message)
        time.sleep(0.5)
    for target in stuck:
        _close_tab(port, target.get("id", ""))
    print(f"STEP 전용 Chrome: 빈 탭 {len(stuck)}개를 닫고 새 탭으로 엽니다", flush=True)


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or type(exc).__name__ == "TimeoutError"


def connect_chrome(p, port: int = PORT, home_url: str = MAIN_URL, name: str = "홈택스"):
    """전용 Chrome에 붙는다. 응답 없는 탭 때문에 멈추면 그 탭을 새 탭으로 바꿔 한 번 더 붙는다.

    p는 sync_playwright()가 준 객체다. 위택스(wetax.login·wetax.slip)도 이것으로 붙는다.
    """
    from submit_guard import playwright_lock

    playwright_lock.install()  # 제출 계열 단추·확인 창 잠금(2026-12-18 사용자 규칙 「제출은 사용자만」)
    endpoint = f"http://127.0.0.1:{port}"
    try:
        return p.chromium.connect_over_cdp(endpoint, timeout=FIRST_CONNECT_MS)
    except Exception as exc:
        if not _is_timeout(exc):
            raise
    _replace_stuck_tabs(port, home_url, name)
    try:
        return p.chromium.connect_over_cdp(endpoint, timeout=RETRY_CONNECT_MS)
    except Exception as exc:
        if _is_timeout(exc):
            raise ChromeUnresponsive(STUCK_MESSAGE.format(name=name)) from exc
        raise


@contextmanager
def hometax_page():
    """전용 Chrome의 홈택스 탭(없으면 새 탭)을 돌려준다. 끝나도 창은 닫지 않는다."""
    from playwright.sync_api import sync_playwright

    ensure_chrome()
    with sync_playwright() as p:
        browser = connect_chrome(p)
        context = browser.contexts[0]
        # 접수증 창(sesw.hometax.go.kr/serp/clipreport.do)은 홈택스 본 화면이 아니므로 뺀다(2026-10-21).
        pages = [pg for pg in context.pages if "hometax.go.kr" in pg.url and "clipreport" not in pg.url]
        page = pages[-1] if pages else context.new_page()
        if "hometax.go.kr" not in page.url:
            page.goto(MAIN_URL)
        yield page
