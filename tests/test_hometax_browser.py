"""전용 Chrome의 탭이 멈췄을 때 새 탭으로 이어 가는지(실제 Chrome·홈택스 없이)."""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading

import pytest

from hometax import browser


class PwTimeout(Exception):
    pass


PwTimeout.__name__ = "TimeoutError"  # Playwright의 TimeoutError 이름 흉내


class FakeChromium:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def connect_over_cdp(self, endpoint, timeout):
        self.calls.append(timeout)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class FakePlaywright:
    def __init__(self, results):
        self.chromium = FakeChromium(results)


@pytest.fixture
def tabs(monkeypatch):
    """탭 목록·열기·닫기·응답을 흉내 낸다. responsive에 든 주소만 응답한다."""
    state = {
        "targets": [{"id": "old", "type": "page", "title": "", "url": browser.MAIN_URL,
                     "webSocketDebuggerUrl": "ws://x/old"}],
        "responsive": set(),
        "opened": [],
        "closed": [],
    }
    monkeypatch.setattr(browser, "_page_targets", lambda port: state["targets"])
    monkeypatch.setattr(browser, "_responds", lambda url, timeout=0: url in state["responsive"])

    def open_tab(port, url):
        state["opened"].append((port, url))
        return {"id": "new", "webSocketDebuggerUrl": "ws://x/new"}

    monkeypatch.setattr(browser, "_open_tab", open_tab)
    monkeypatch.setattr(browser, "_close_tab", lambda port, target_id: state["closed"].append(target_id))
    monkeypatch.setattr(browser, "NEW_TAB_SECONDS", 0.2)
    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    return state


def test_정상_연결이면_탭을_건드리지_않는다(tabs):
    p = FakePlaywright(["browser"])
    assert browser.connect_chrome(p) == "browser"
    assert p.chromium.calls == [browser.FIRST_CONNECT_MS]
    assert tabs["opened"] == [] and tabs["closed"] == []


def test_응답_없는_탭은_새_탭으로_바꾸고_다시_붙는다(tabs):
    tabs["responsive"] = {"ws://x/new"}
    p = FakePlaywright([PwTimeout("Timeout 10000ms exceeded"), "browser"])
    assert browser.connect_chrome(p) == "browser"
    assert p.chromium.calls == [browser.FIRST_CONNECT_MS, browser.RETRY_CONNECT_MS]
    assert tabs["opened"] == [(browser.PORT, browser.MAIN_URL)]
    assert tabs["closed"] == ["old"]


def test_확인_창이_떠_있거나_늦은_화면_탭은_닫지_않고_안내_오류로_끝난다(tabs):
    # 제목이 있는 탭은 브라우저 확인 창(「제출하시겠습니까?」)이 떠 있거나 PC가 바빠 늦을 뿐일 수 있다.
    tabs["targets"].append({"id": "confirm", "type": "page", "title": "국세청 홈택스", "url": browser.MAIN_URL,
                            "webSocketDebuggerUrl": "ws://x/confirm"})
    tabs["responsive"] = {"ws://x/new"}
    p = FakePlaywright([PwTimeout("t1")])
    with pytest.raises(browser.ChromeUnresponsive, match="확인 창") as raised:
        browser.connect_chrome(p)
    assert "PC가 바쁘면" in str(raised.value)
    assert tabs["opened"] == [] and tabs["closed"] == []


def test_about_blank_탭도_빈_탭으로_본다():
    assert browser._is_blank({"title": "about:blank", "url": "about:blank"})
    assert browser._is_blank({"title": "  ", "url": browser.MAIN_URL})
    assert not browser._is_blank({"title": "국세청 홈택스", "url": browser.MAIN_URL})


def test_탭이_모두_답하는데_연결이_안_되면_PC가_바쁠_수_있다고_알린다(tabs):
    tabs["targets"][0]["title"] = "국세청 홈택스"
    tabs["responsive"] = {"ws://x/old"}
    p = FakePlaywright([PwTimeout("t1"), PwTimeout("t2")])
    with pytest.raises(browser.ChromeUnresponsive, match="PC가 바쁘면 잠시 뒤 다시 실행"):
        browser.connect_chrome(p)
    assert tabs["opened"] == [] and tabs["closed"] == []


def test_빈_탭은_계산에_답해도_바꾼다(tabs):
    # 멈춘 빈 탭이 Runtime.evaluate에는 답하면서 Playwright 연결을 막은 실측(2026-12-12)
    tabs["responsive"] = {"ws://x/old", "ws://x/new"}
    p = FakePlaywright([PwTimeout("t1"), "browser"])
    assert browser.connect_chrome(p) == "browser"
    assert tabs["closed"] == ["old"]


def test_응답하는_탭은_닫지_않는다(tabs):
    tabs["targets"].append({"id": "ok", "type": "page", "title": "국세청 홈택스", "url": browser.MAIN_URL,
                            "webSocketDebuggerUrl": "ws://x/ok"})
    tabs["responsive"] = {"ws://x/new", "ws://x/ok"}
    browser._replace_stuck_tabs(browser.PORT, browser.MAIN_URL, "홈택스")
    assert tabs["closed"] == ["old"]


def test_새_탭도_응답하지_않으면_안내_오류로_끝난다(tabs):
    p = FakePlaywright([PwTimeout("Timeout 10000ms exceeded")])
    with pytest.raises(browser.ChromeUnresponsive, match="안내·권한 창"):
        browser.connect_chrome(p)
    # 새 탭은 닫고, 원래 탭은 남긴다(창이 통째로 닫히지 않게).
    assert tabs["closed"] == ["new"]


def test_바꾼_뒤에도_연결이_시간_초과면_안내_오류로_끝난다(tabs):
    tabs["responsive"] = {"ws://x/new"}
    p = FakePlaywright([PwTimeout("t1"), PwTimeout("t2")])
    with pytest.raises(browser.ChromeUnresponsive, match="안내·권한 창"):
        browser.connect_chrome(p)


def test_위택스도_같은_방법으로_위택스_탭을_연다(tabs):
    tabs["responsive"] = {"ws://x/new"}
    p = FakePlaywright([PwTimeout("t1"), PwTimeout("t2")])
    with pytest.raises(browser.ChromeUnresponsive, match="위택스 전용 Chrome"):
        browser.connect_chrome(p, 9334, "https://www.wetax.go.kr/login.do", "위택스")
    assert tabs["opened"] == [(9334, "https://www.wetax.go.kr/login.do")]


def test_시간_초과가_아닌_연결_오류는_그대로_올린다(tabs):
    p = FakePlaywright([ConnectionRefusedError("refused")])
    with pytest.raises(ConnectionRefusedError):
        browser.connect_chrome(p)
    assert tabs["opened"] == []


def _serve_once(answer: bool):
    """웹소켓 손잡기만 하고, answer면 id 1에 답하는 가짜 devtools 탭."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def run():
        conn, _ = server.accept()
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            key = next(line.split(b":", 1)[1].strip() for line in data.split(b"\r\n")
                       if line.lower().startswith(b"sec-websocket-key"))
            accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            first, second = conn.recv(2)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", conn.recv(2))[0]
            mask = conn.recv(4)
            body = b""
            while len(body) < size:
                body += conn.recv(size - len(body))
            request = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(body)))
            if answer:
                # 다른 알림이 먼저 와도 id로 답을 가려낸다.
                for message in ({"method": "Runtime.executionContextCreated"}, {"id": request["id"], "result": {}}):
                    payload = json.dumps(message).encode()
                    conn.sendall(struct.pack(">BB", 0x81, len(payload)) + payload)
            else:
                threading.Event().wait(2)
        server.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return f"ws://127.0.0.1:{port}/devtools/page/X", thread


def test_응답하는_탭을_알아본다():
    url, thread = _serve_once(answer=True)
    assert browser._responds(url, timeout=3)
    thread.join(3)


def test_답이_없는_탭은_짧게_기다리고_응답_없음으로_본다():
    url, thread = _serve_once(answer=False)
    assert not browser._responds(url, timeout=0.5)
    thread.join(3)


def test_열리지_않는_주소는_응답_없음으로_본다():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    assert not browser._responds(f"ws://127.0.0.1:{port}/devtools/page/X", timeout=0.5)
