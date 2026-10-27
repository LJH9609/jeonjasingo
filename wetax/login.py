"""Chrome 위택스 공동인증서 로그인. 비밀값은 DPAPI 저장소와 프로세스 메모리에서만 사용한다.

사용자가 앱의 자동 로그인 설정에서 비밀번호를 한 번 입력한다.
py -m wetax.login login 은 설정된 인증서로 정상 로그인 화면만 조작한다.
인증서 오류·여러 인증서 오식별·추가 인증에서는 재시도하지 않는다.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import os
import re
from pathlib import Path
import sys
import time


STORE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "yangdoseoksa" / "wetax_credentials.json"
PORT = 9334
ENTROPY = b"yangdoseoksa-wetax"


@dataclass(frozen=True)
class LoginSecret:
    certificate_name: str
    password: str = field(repr=False)


def _protect(text: str) -> str:
    import win32crypt
    encrypted = win32crypt.CryptProtectData(text.encode("utf-8"), "wetax", ENTROPY, None, None, 0)
    return "dpapi:" + base64.b64encode(encrypted).decode("ascii")


def _unprotect(token: str) -> str:
    import win32crypt
    if not token.startswith("dpapi:"):
        raise ValueError("암호화되지 않은 위택스 인증정보는 읽지 않습니다.")
    return win32crypt.CryptUnprotectData(base64.b64decode(token[6:]), ENTROPY, None, None, 0)[1].decode("utf-8")


def save(certificate_name: str, password: str) -> None:
    if not password:
        raise ValueError("인증서 비밀번호를 입력하세요.")
    protected = _protect(json.dumps({"certificate_name": certificate_name.strip(), "password": password}, ensure_ascii=False))
    STORE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STORE.with_name(STORE.name + ".tmp")
    temporary.write_text(json.dumps({"secret": protected}), encoding="utf-8")
    temporary.replace(STORE)


def load() -> LoginSecret:
    if not STORE.is_file():
        raise RuntimeError("위택스 자동 로그인 설정이 없습니다. 앱에서 「자동 로그인 설정」을 먼저 입력하세요.")
    payload = json.loads(_unprotect(json.loads(STORE.read_text(encoding="utf-8"))["secret"]))
    return LoginSecret(payload["certificate_name"], payload["password"])


def save_from_file(path: Path) -> None:
    """사용자가 지정한 파일만 읽고 원본을 보존하며 DPAPI로 저장한다."""
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp949", "utf-16"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("인증정보 파일 인코딩을 읽지 못했습니다.")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    values = {}
    for line in lines:
        match = re.match(r"^([^:：=]+?)\s*[:：=]\s*(.+)$", line)
        if not match:
            continue
        key = match[1].replace(" ", "").lower()
        if key in ("비밀번호", "비번", "암호", "pw", "password"):
            values["password"] = match[2].strip()
        elif key in ("인증서이름", "인증서명", "인증서", "이름", "certificate_name", "name"):
            values["name"] = match[2].strip()
    if set(values) == {"name", "password"}:
        save(values["name"], values["password"])
    elif not values and len(lines) == 2:
        save(lines[0], lines[1])
    else:
        raise ValueError("인증서 이름과 비밀번호 두 항목을 식별하지 못했습니다.")


def is_logged_in(page) -> bool:
    return page.get_by_text("로그아웃", exact=True).filter(visible=True).count() > 0


def _cert_frame(page):
    # 2026-10-23 위택스 공개 로그인 화면·KeySharpBiz HTML 구성에서 확인한 프레임이다.
    frame = page.frame(name="cxsignIfr")
    return frame if frame is not None and frame.locator("#certpwd:visible").count() else None


def enter_certificate(frame, secret: LoginSecret) -> None:
    rows = frame.locator("#grid tr[recid]:visible")
    candidates = rows.filter(has_text=secret.certificate_name) if secret.certificate_name else rows
    if candidates.count() != 1:
        raise RuntimeError("설정한 인증서를 한 개로 식별하지 못했습니다. 자동 로그인 설정의 인증서 이름을 확인하세요.")
    candidates.first.click()
    field = frame.locator("#certpwd:visible")
    confirm = frame.locator(".password_area .btn_area a.btn_org:visible")
    if field.count() != 1 or confirm.count() != 1:
        raise RuntimeError("위택스 인증서 입력 화면이 달라졌습니다. 자동 입력을 멈춥니다.")
    field.click()
    field.press_sequentially(secret.password, delay=40)
    confirm.click()


def login_page(page, secret: LoginSecret, timeout: float = 60) -> None:
    if is_logged_in(page):
        return
    page.goto("https://www.wetax.go.kr/login.do")
    if is_logged_in(page):
        return
    alerts: list[bool] = []

    def unexpected_dialog(dialog):
        alerts.append(True)
        dialog.dismiss()  # 알 수 없는 인증 확인을 승인하거나 비밀번호를 재입력하지 않는다.

    page.on("dialog", unexpected_dialog)
    try:
        buttons = page.locator("#btnCertLogin:visible, #btnBzCertLogin:visible")
        if buttons.count() != 1:
            raise RuntimeError("위택스 공동인증서 로그인 버튼을 한 개로 확인하지 못했습니다.")
        buttons.first.click()
        deadline = time.monotonic() + timeout
        signed = False
        while time.monotonic() < deadline:
            if alerts:
                raise RuntimeError("인증 중 알림이 발생해 멈췄습니다. Chrome 안내를 확인하세요. 비밀번호를 재시도하지 않습니다.")
            if is_logged_in(page):
                return
            if not signed:
                from . import native_login
                hwnd = native_login.find_window()
                if hwnd is not None:
                    native_login.enter(hwnd, secret)
                    signed = True
                    continue
            frame = _cert_frame(page)
            if frame is not None:
                if not signed:
                    enter_certificate(frame, secret)
                    signed = True
                else:
                    text = frame.locator("body").inner_text()
                    if any(message in text for message in ("비밀번호가 틀", "비밀번호 오류", "일치하지 않", "암호가 틀")):
                        raise RuntimeError("인증서 비밀번호 오류 안내가 보여 멈췄습니다. 자동 재시도하지 않습니다.")
            time.sleep(0.25)
        raise TimeoutError("위택스 자동 로그인 완료를 확인하지 못했습니다. 보안프로그램·인증서 선택·추가 인증을 Chrome에서 확인하세요.")
    finally:
        page.remove_listener("dialog", unexpected_dialog)


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if len(argv) == 2 and argv[0] == "save":
            save_from_file(Path(argv[1]))
            print('RESULT {"saved":true}')
            return 0
        if argv == ["save-stdin"]:
            payload = json.load(sys.stdin)
            save(payload.get("certificate_name", ""), payload["password"])
            print('RESULT {"saved":true}')
            return 0
        if argv == ["login"]:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as playwright:
                browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
                pages = [page for page in browser.contexts[0].pages if page.url.startswith("https://www.wetax.go.kr/")]
                if not pages:
                    raise RuntimeError("위택스 전용 Chrome 창을 먼저 여세요.")
                page = pages[-1]
                if not is_logged_in(page):
                    login_page(page, load())
            print('RESULT {"logged_in":true}')
            return 0
        raise ValueError("사용법: py -m wetax.login login")
    except Exception:
        # 암호화/파싱/외부 모듈 오류에도 입력값이나 비밀번호를 로그에 내지 않는다.
        print("ERROR 위택스 자동 로그인 또는 설정에 실패했습니다. 로컬 설정과 Chrome 인증 안내를 확인하세요.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
