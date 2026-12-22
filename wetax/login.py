"""Chrome 위택스 공동인증서 로그인(공통 로그인 금고 `cert` 항목 연동).

이중 읽기 순서:
1. 공통 로그인 금고 `cert` 항목(인증서 이름·순번·비밀번호 — 지방세 프로그램과 단일화)
2. 미등록 시 기존 `%LOCALAPPDATA%\\yangdoseoksa\\wetax_credentials.json`(DPAPI, 엔트로피 `yangdoseoksa-wetax`)

인증서 비밀번호 거절 시 `report_login("cert", ok=False, reason="auth_rejected")`로 잠금을 공유하며,
`AUTH_BLOCKED` 상태이면 시도하지 않고 종료 코드 4로 즉시 중단한다.

Chrome은 디버그 포트 없이 Playwright `launch_persistent_context(channel="chrome", headless=False)`로
직접 띄워 위택스 보안프로그램(CrossEX/KeySharp)과 정상 연동한다.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import queue
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, TypeVar

import submit_guard

from . import browser as wetax_browser
from . import native_login

CONSUMER = "전자신고"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CANCELLED = 2
EXIT_NEED_LOGIN = 3
EXIT_AUTH_BLOCKED = 4

STORE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "yangdoseoksa" / "wetax_credentials.json"
ENTROPY = b"yangdoseoksa-wetax"

INSTALL_DIALOG_MESSAGE = (
    "위택스 보안프로그램 설치 안내 알림이 떠서 자동 로그인을 멈췄습니다. "
    "설치 페이지로 이동하지 않았습니다. 보안프로그램 설치 상태와 Chrome 「기기에 있는 앱」 권한을 확인하세요."
)

_INSTALL_DIALOG_PATTERNS: tuple[str, ...] = (
    "설치페이지로이동",
    "인증서프로그램설치",
    "보안프로그램설치",
    "프로그램설치페이지",
    "설치가필요",
    "설치후이용",
    "설치하시기",
    "보안모듈설치",
    "미설치",
)

_CERT_REJECTED_PATTERNS: tuple[str, ...] = (
    "비밀번호가 틀",
    "비밀번호가 일치하지",
    "비밀번호가 올바르지",
    "비밀번호가 잘못",
    "비밀번호를 잘못",
    "비밀번호가 맞지 않",
    "비밀번호 불일치",
    "틀린 비밀번호",
    "잘못된 비밀번호",
    "올바르지 않은 비밀번호",
    "일치하지 않",
    "암호가 틀",
    "암호가 일치하지",
    "암호가 올바르지",
    "암호가 잘못",
    "암호를 잘못",
    "암호가 맞지 않",
    "암호 불일치",
    "틀린 암호",
    "잘못된 암호",
    "올바르지 않은 암호",
    "인증서 로그인에 실패",
)

# "비밀번호 오류 시 인증서가 잠깁니다" 같은 조건 안내 문구는 제외하고 실제 오류 통지만 잡는다.
_CERT_ERROR_NOTICE_PATTERN = re.compile(r"(?:비밀번호|암호)\s*오류(?!\s*시)")

_T = TypeVar("_T")


class WetaxLoginError(RuntimeError):
    """위택스 로그인 과정에서 사용자에게 안전하게 알릴 한국어 오류(비밀 원문 미포함)."""


class InstallDialogError(WetaxLoginError):
    """위택스 보안프로그램 설치 안내 알림이 떴을 때 발생한다(비밀번호 거절 아님)."""


class NeedLoginError(RuntimeError):
    """금고와 구형 저장소 모두에 위택스 인증서 설정이 없을 때 발생한다(종료 코드 3)."""

    exit_code = EXIT_NEED_LOGIN

    def __init__(self, item_ref: str = "cert", message: str = "") -> None:
        self.item_ref = item_ref
        super().__init__(
            message or "위택스 자동 로그인 설정이 없습니다. 앱에서 「자동 로그인 설정」을 먼저 입력하세요."
        )


class AuthBlockedCredentialError(RuntimeError):
    """직전 인증서 비밀번호 거절로 잠금 방지 상태일 때 발생한다(종료 코드 4)."""

    exit_code = EXIT_AUTH_BLOCKED

    def __init__(self, item_ref: str = "cert", message: str = "") -> None:
        self.item_ref = item_ref
        super().__init__(
            message
            or (
                f"'{item_ref}' 항목이 직전 비밀번호 거절로 잠금 방지 중입니다. "
                "자동 재시도하지 않습니다. 로그인 금고에서 인증서 비밀번호를 확인한 뒤 다시 저장하세요."
            )
        )


class AuthRejectedError(RuntimeError):
    """위택스 인증서 비밀번호 거절 안내가 감지되었을 때 발생한다."""

    exit_code = EXIT_AUTH_BLOCKED

    def __init__(self, message: str, *, item_ref: str = "cert") -> None:
        self.item_ref = item_ref
        super().__init__(message)


def _validate_store_path(path: Path) -> Path:
    """테스트 격리 가드 훅(기본 구현은 경로를 그대로 반환한다)."""
    return path


def _import_vault_link() -> ModuleType | None:
    try:
        import vault_link  # type: ignore[import-not-found]

        return vault_link
    except ImportError:
        pass
    link_path = Path(__file__).resolve().parents[1] / "vault_link.py"
    if not link_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("vault_link", str(link_path))
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules["vault_link"] = module
    spec.loader.exec_module(module)
    return module


def _load_jhvault_module() -> ModuleType | None:
    link = _import_vault_link()
    if link is None or link.is_disabled():
        return None
    try:
        return link.load_module()
    except Exception:
        return None


def open_vault(*, vault_dir: str | os.PathLike[str] | None = None) -> Any | None:
    """공통 로그인 금고 인스턴스를 연다. 비활성화됐거나 PC에 없으면 ``None``."""
    link = _import_vault_link()
    if link is None or link.is_disabled():
        return None
    try:
        return link.load(vault_dir=vault_dir)
    except Exception:
        return None


def _register_secret(value: Any) -> None:
    mod = sys.modules.get("jhvault")
    get_masker = getattr(mod, "get_process_masker", None) if mod is not None else None
    if callable(get_masker):
        try:
            get_masker().register(value)
        except Exception:
            pass


def _mask_text(text: str) -> str:
    if not text:
        return text
    masked = str(text)
    mod = sys.modules.get("jhvault")
    get_masker = getattr(mod, "get_process_masker", None) if mod is not None else None
    if callable(get_masker):
        try:
            masked = get_masker().mask(masked)
        except Exception:
            pass
    return masked


def _is_error_type(exc: BaseException, jhv: ModuleType | None, name: str) -> bool:
    if jhv is not None:
        cls = getattr(jhv, name, None)
        if isinstance(cls, type) and isinstance(exc, cls):
            return True
    return type(exc).__name__ == name


def _is_auth_rejected_message(text: str) -> bool:
    if not text:
        return False
    normalized = " ".join(str(text).split())
    if not normalized:
        return False
    if any(message in normalized for message in _CERT_REJECTED_PATTERNS):
        return True
    return bool(_CERT_ERROR_NOTICE_PATTERN.search(normalized))


def is_install_dialog_message(text: str) -> bool:
    """보안프로그램 설치 안내·설치 페이지 이동 알림인지 판별한다."""
    if not text:
        return False
    compact = "".join(str(text).split())
    return any(pattern in compact for pattern in _INSTALL_DIALOG_PATTERNS)


def classify_dialog(text: str) -> Literal["install", "rejected", "notice"]:
    """위택스 JS 대화상자 문구를 설치 안내('install')·암호 거절('rejected')·일반 안내('notice')로 구분한다."""
    if is_install_dialog_message(text):
        return "install"
    if _is_auth_rejected_message(text):
        return "rejected"
    return "notice"


@dataclass(frozen=True)
class LoginSecret:
    certificate_name: str
    password: Any = field(repr=False)
    cert_index: int | None = None
    source: str = "legacy"
    vault: Any = field(default=None, repr=False, compare=False)

    def use_password(self, fn: Callable[[str], _T]) -> _T:
        """``Secret``이면 ``use()``로, 문자열이면 마스킹 등록 후 ``fn``에만 전달한다."""
        use_fn = getattr(self.password, "use", None)
        if callable(use_fn):
            return use_fn(fn)
        raw = str(self.password)
        _register_secret(raw)
        return fn(raw)


def _protect(text: str) -> str:
    try:
        import win32crypt

        encrypted = win32crypt.CryptProtectData(text.encode("utf-8"), "wetax", ENTROPY, None, None, 0)
        return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
    except ImportError:
        jhv = _load_jhvault_module()
        if jhv is not None:
            backend = jhv.WindowsDpapi()
            if backend.available():
                encrypted = backend.protect(text.encode("utf-8"), ENTROPY)
                return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
        raise


def _unprotect(token: str) -> str:
    if not token.startswith("dpapi:"):
        raise ValueError("암호화되지 않은 위택스 인증정보는 읽지 않습니다.")
    raw = base64.b64decode(token[6:])
    try:
        import win32crypt

        return win32crypt.CryptUnprotectData(raw, ENTROPY, None, None, 0)[1].decode("utf-8")
    except ImportError:
        jhv = _load_jhvault_module()
        if jhv is not None:
            backend = jhv.WindowsDpapi()
            if backend.available():
                return backend.unprotect(raw, ENTROPY).decode("utf-8")
        raise


def report_login(
    *,
    ok: bool,
    reason: str = "",
    vault: Any = None,
    consumer: str = CONSUMER,
) -> Any | None:
    """공동인증서 로그인 결과를 공통 금고 `cert` 항목에 보고한다."""
    active_vault = vault if vault is not None else open_vault()
    if active_vault is None:
        return None
    try:
        return active_vault.report_login("cert", ok=ok, reason=reason, consumer=consumer)
    except Exception:
        return None


def save(certificate_name: str, password: str) -> None:
    """구형 로컬 DPAPI 저장(금고 미설치 폴백·기존 호환용)."""
    if not password:
        raise ValueError("인증서 비밀번호를 입력하세요.")
    _register_secret(password)
    protected = _protect(
        json.dumps({"certificate_name": certificate_name.strip(), "password": password}, ensure_ascii=False)
    )
    store = _validate_store_path(STORE)
    store.parent.mkdir(parents=True, exist_ok=True)
    temporary = store.with_name(store.name + ".tmp")
    temporary.write_text(json.dumps({"secret": protected}), encoding="utf-8")
    temporary.replace(store)


def load(*, vault: Any = None, consumer: str = CONSUMER) -> LoginSecret:
    """공통 금고 `cert` 항목을 먼저 읽고, 미등록 시 기존 `wetax_credentials.json`을 읽는다.

    `cert`가 `AUTH_BLOCKED` 상태이면 구형 파일로 폴백하지 않고 즉시 `AuthBlockedCredentialError`(종료 코드 4)를 낸다.
    """
    jhv = _load_jhvault_module()
    active_vault = vault if vault is not None else open_vault()
    if active_vault is not None:
        try:
            item = active_vault.open("cert", consumer=consumer)
        except Exception as exc:
            if _is_error_type(exc, jhv, "AuthBlockedError"):
                ref = getattr(exc, "item_ref", "cert")
                raise AuthBlockedCredentialError(ref, _mask_text(str(exc))) from None
            if _is_error_type(exc, jhv, "NotRegisteredError"):
                item = None
            elif _is_error_type(exc, jhv, "VaultCorruptedError"):
                raise RuntimeError(_mask_text(str(exc))) from None
            else:
                raise
        if item is not None:
            cert_name = item.text("cert_name", "")
            idx_raw = item.text("cert_index", "")
            cert_index = int(idx_raw) if idx_raw.isdigit() else None
            return LoginSecret(
                certificate_name=cert_name,
                password=item.secret("password"),
                cert_index=cert_index,
                source="vault",
                vault=active_vault,
            )

    store = _validate_store_path(STORE)
    if store.is_file():
        payload = json.loads(_unprotect(json.loads(store.read_text(encoding="utf-8"))["secret"]))
        _register_secret(payload["password"])
        return LoginSecret(
            payload["certificate_name"],
            payload["password"],
            source="legacy",
            vault=active_vault,
        )

    raise NeedLoginError("cert")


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


def _close_popups(page) -> None:
    """'오늘 하루 그만보기'·'닫기' 류 안내 팝업을 가볍게 정리한다."""
    evaluate = getattr(page, "evaluate", None)
    if not callable(evaluate):
        return
    try:
        evaluate(r"""() => {
            const re = /오늘\s*하루\s*그만\s*보기/;
            for (const el of document.querySelectorAll('label, span, a, button')) {
                if (re.test(el.textContent || '') && el.offsetParent !== null) el.click();
            }
            for (const el of document.querySelectorAll('a, button')) {
                if (/^\s*닫기\s*$/.test(el.textContent || '') && el.offsetParent !== null) el.click();
            }
        }""")
    except Exception:
        pass


def _cert_frame(page):
    # 2026-10-23 위택스 공개 로그인 화면·KeySharpBiz HTML 구성에서 확인한 프레임이다.
    frame = page.frame(name="cxsignIfr")
    return frame if frame is not None and frame.locator("#certpwd:visible").count() else None


def enter_certificate(frame, secret: LoginSecret) -> None:
    rows = frame.locator("#grid tr[recid]:visible")
    if secret.certificate_name:
        candidates = rows.filter(has_text=secret.certificate_name)
        if candidates.count() != 1:
            raise WetaxLoginError("설정한 인증서를 한 개로 식별하지 못했습니다. 자동 로그인 설정의 인증서 이름을 확인하세요.")
        candidates.first.click()
    else:
        total = rows.count()
        if total == 1:
            rows.first.click()
        elif secret.cert_index is not None and 1 <= secret.cert_index <= total:
            rows.nth(secret.cert_index - 1).click()
        else:
            raise WetaxLoginError("설정한 인증서를 한 개로 식별하지 못했습니다. 자동 로그인 설정의 인증서 이름을 확인하세요.")
    field_el = frame.locator("#certpwd:visible")
    confirm = frame.locator(".password_area .btn_area a.btn_org:visible")
    if field_el.count() != 1 or confirm.count() != 1:
        raise WetaxLoginError("위택스 인증서 입력 화면이 달라졌습니다. 자동 입력을 멈춥니다.")
    field_el.click()
    secret.use_password(lambda pw: field_el.press_sequentially(pw, delay=40))
    confirm.click()


def login_page(page, secret: LoginSecret, timeout: float = 60) -> None:
    if is_logged_in(page):
        return
    page.goto(wetax_browser.WETAX_LOGIN_URL)
    _close_popups(page)
    if is_logged_in(page):
        return

    install_alerts: list[str] = []
    rejected_alerts: list[str] = []
    post_sign_alerts: list[str] = []
    signing = False
    signed = False
    native_baseline: dict[str, Any] | None = None

    def handle_dialog(dialog):
        raw_msg = getattr(dialog, "message", "")
        if callable(raw_msg):
            raw_msg = raw_msg()
        msg = _mask_text(str(raw_msg or ""))
        kind = classify_dialog(msg)
        if kind == "install":
            install_alerts.append(msg)
            dialog.dismiss()
            return
        if kind == "rejected":
            rejected_alerts.append(msg)
            dialog.dismiss()
            return
        if not signing and not signed and not submit_guard.is_submit_dialog(msg):  # 제출을 묻는 창은 받지 않는다
            accept = getattr(dialog, "accept", None)
            if callable(accept):
                accept()
            else:
                dialog.dismiss()
            return
        post_sign_alerts.append(msg)
        dialog.dismiss()  # 서명 중·직후 알 수 없는 인증 확인은 승인하거나 재시도하지 않는다.

    page.on("dialog", handle_dialog)
    try:
        buttons = page.locator("#btnCertLogin:visible, #btnBzCertLogin:visible")
        if buttons.count() != 1:
            raise WetaxLoginError("위택스 공동인증서 로그인 버튼을 한 개로 확인하지 못했습니다.")
        buttons.first.click()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if install_alerts:
                raise InstallDialogError(INSTALL_DIALOG_MESSAGE)
            if rejected_alerts:
                if signed:
                    report_login(ok=False, reason="auth_rejected", vault=secret.vault)
                    raise AuthRejectedError(
                        "인증서 비밀번호 오류 알림이 발생해 멈췄습니다. Chrome 안내를 확인하세요. 비밀번호를 재시도하지 않습니다."
                    )
                raise WetaxLoginError("인증 중 비밀번호 오류 알림이 발생해 멈췄습니다. Chrome 안내를 확인하세요.")
            if post_sign_alerts:
                raise WetaxLoginError("인증 중 알림이 발생해 멈췄습니다. Chrome 안내를 확인하세요. 비밀번호를 재시도하지 않습니다.")
            if is_logged_in(page):
                if signed:
                    report_login(ok=True, vault=secret.vault)
                return
            if signed and native_baseline is not None:
                rejection = native_login.find_rejection_window(native_baseline, _is_auth_rejected_message)
                if rejection:
                    report_login(ok=False, reason="auth_rejected", vault=secret.vault)
                    raise AuthRejectedError(
                        "인증서 비밀번호가 거절되어 자동 로그인을 멈췄습니다. 비밀번호를 재시도하지 않습니다."
                    )
            if not signed:
                hwnd = native_login.find_window()
                if hwnd is not None:
                    signing = True
                    native_baseline = native_login.enter(hwnd, secret)
                    signed = True
                    continue
            frame = _cert_frame(page)
            if frame is not None:
                if not signed:
                    signing = True
                    enter_certificate(frame, secret)
                    signed = True
                else:
                    text = frame.locator("body").inner_text()
                    if _is_auth_rejected_message(text):
                        report_login(ok=False, reason="auth_rejected", vault=secret.vault)
                        raise AuthRejectedError(
                            "인증서 비밀번호 오류 안내가 보여 멈췄습니다. 자동 재시도하지 않습니다."
                        )
            time.sleep(0.25)
        raise WetaxLoginError("위택스 자동 로그인 완료를 확인하지 못했습니다. 보안프로그램·인증서 선택·추가 인증을 Chrome에서 확인하세요.")
    finally:
        page.remove_listener("dialog", handle_dialog)


def _start_command_reader(stream: Any) -> queue.Queue[str | None]:
    commands: queue.Queue[str | None] = queue.Queue()

    def _reader() -> None:
        try:
            for line in stream:
                commands.put(line.strip().upper())
        except Exception:
            pass
        finally:
            commands.put(None)

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    return commands


def run_native_sign(
    secret: LoginSecret,
    *,
    timeout: float = 30.0,
    watch_timeout: float = 90.0,
    stdin: Any = None,
    stdout: Any = None,
    poll_interval: float = 0.2,
) -> int:
    """Node(`wetax/chrome.mjs`)가 띄운 Chrome의 네이티브 인증서 창을 stdin/stdout 프로토콜로 처리한다.

    프로토콜:
    - Python → stdout: `READY` (금고·의존성 확인 완료, `#btnCertLogin` 클릭 가능)
    - Node   → stdin : `SIGN` (클릭 완료, 창 대기 시작) 또는 `ABORT`
    - Python → stdout: `SIGNED` (암호 입력 및 확인 완료, 거절 알림 감시 중)
    - Node   → stdin : `OK` (로그인 완료 보고) / `REJECTED` (JS 거절 알림 보고) / `ABORT`
    """
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    native_login.ensure_available()

    commands = _start_command_reader(in_stream)
    print("READY", file=out_stream, flush=True)

    # Node가 #btnCertLogin 클릭 직후 보내는 SIGN(또는 ABORT/EOF)을 기다린다.
    try:
        cmd = commands.get(timeout=max(timeout, 30.0))
    except queue.Empty:
        return EXIT_OK
    if cmd != "SIGN":
        return EXIT_OK

    # 1) "전자 서명 작성" 창을 기다린다(중간에 ABORT/EOF가 오면 즉시 종료).
    deadline = time.monotonic() + timeout
    hwnd: int | None = None
    deferred_events: list[str] = []
    eof_seen = False
    while time.monotonic() < deadline:
        try:
            next_cmd = commands.get_nowait()
        except queue.Empty:
            next_cmd = ""
        if next_cmd == "ABORT":
            return EXIT_OK
        if next_cmd is None:
            eof_seen = True
            if not deferred_events:
                return EXIT_OK
        elif next_cmd:
            deferred_events.append(next_cmd)
        hwnd = native_login.find_window()
        if hwnd is not None:
            break
        time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))

    if hwnd is None:
        raise WetaxLoginError(
            "인증서 창(전자 서명 작성)이 나타나지 않았습니다. "
            "위택스 보안프로그램 설치 상태와 Chrome 「기기에 있는 앱」 권한을 확인하세요."
        )

    baseline = native_login.enter(hwnd, secret)
    print("SIGNED", file=out_stream, flush=True)

    # 2) 로그인 완료(OK) 또는 JS/네이티브 거절 알림을 감시한다.
    watch_deadline = time.monotonic() + watch_timeout
    while time.monotonic() < watch_deadline:
        rejection = native_login.find_rejection_window(baseline, _is_auth_rejected_message)
        if rejection:
            report_login(ok=False, reason="auth_rejected", vault=secret.vault)
            raise AuthRejectedError(
                "인증서 비밀번호가 거절되어 자동 로그인을 멈췄습니다. 비밀번호를 재시도하지 않습니다."
            )

        event: str | None
        if deferred_events:
            event = deferred_events.pop(0)
        elif eof_seen:
            event = None
        else:
            try:
                event = commands.get_nowait()
            except queue.Empty:
                event = ""
        if event == "OK":
            report_login(ok=True, vault=secret.vault)
            print('RESULT {"logged_in":true}', file=out_stream, flush=True)
            return EXIT_OK
        if event == "REJECTED":
            report_login(ok=False, reason="auth_rejected", vault=secret.vault)
            raise AuthRejectedError(
                "인증서 비밀번호 오류 알림이 발생해 멈췄습니다. Chrome 안내를 확인하세요. 비밀번호를 재시도하지 않습니다."
            )
        if event is None or event == "ABORT":
            return EXIT_OK

        time.sleep(min(poll_interval, max(0.0, watch_deadline - time.monotonic())))

    return EXIT_OK


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if len(argv) == 2 and argv[0] == "save":
            save_from_file(Path(argv[1]))
            print('RESULT {"saved":true}')
            return EXIT_OK
        if argv == ["save-stdin"]:
            payload = json.load(sys.stdin)
            save(payload.get("certificate_name", ""), payload["password"])
            print('RESULT {"saved":true}')
            return EXIT_OK
        if argv and argv[0] == "native-sign":
            timeout = 30.0
            if len(argv) == 3 and argv[1] == "--timeout":
                timeout = float(argv[2])
            elif len(argv) != 1:
                raise ValueError("사용법: py -m wetax.login native-sign [--timeout 초]")
            # AUTH_BLOCKED 또는 NEED_LOGIN이면 재실행·창 탐색 전에 즉시 차단한다.
            secret = load()
            reexec_code = wetax_browser.reexec_if_needed("wetax.login", argv, require_playwright=False)
            if reexec_code is not None:
                return reexec_code
            return run_native_sign(secret, timeout=timeout)
        if argv == ["login"]:
            # AUTH_BLOCKED 또는 NEED_LOGIN이면 Chrome을 띄우기 전에 즉시 차단한다.
            secret = load()
            reexec_code = wetax_browser.reexec_if_needed("wetax.login", argv, require_playwright=True)
            if reexec_code is not None:
                return reexec_code
            with wetax_browser.wetax_page() as page:
                if not is_logged_in(page):
                    login_page(page, secret)
            print('RESULT {"logged_in":true}')
            return EXIT_OK
        raise ValueError("사용법: py -m wetax.login login")
    except NeedLoginError as exc:
        print(f"NEED_LOGIN {exc.item_ref}")
        print(f"ERROR {_mask_text(str(exc))}")
        return EXIT_NEED_LOGIN
    except (AuthBlockedCredentialError, AuthRejectedError) as exc:
        print(f"AUTH_BLOCKED {exc.item_ref}")
        print(f"ERROR {_mask_text(str(exc))}")
        return EXIT_AUTH_BLOCKED
    except (WetaxLoginError, native_login.CertDialogError) as exc:
        print(f"ERROR {_mask_text(str(exc))}")
        return EXIT_ERROR
    except Exception:
        # 암호화/파싱/외부 모듈 오류에도 입력값이나 비밀번호를 로그에 내지 않는다.
        print("ERROR 위택스 자동 로그인 또는 설정에 실패했습니다. 로컬 설정과 Chrome 인증 안내를 확인하세요.")
        return EXIT_ERROR


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("wetax.login", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
