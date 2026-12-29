"""홈택스 아이디·비밀번호·인증서 비밀번호를 공통 로그인 금고(JHLoginVault) 우선으로 읽는다.

이중 읽기 순서:
1. 공통 로그인 금고(`hometax` 항목, 인증서 비밀번호는 `hometax.cert_password → cert → hometax.password`)
2. 미등록 시 기존 `%LOCALAPPDATA%\\yangdoseoksa\\hometax_credentials.json`(DPAPI)

평문 파일 저장(`save_from_file`)은 구형 호환용으로만 유지하며, 권장 경로는 공통 로그인 금고 카드 창이다.
값은 프로세스 메모리(`Secret.use()`) 안에서만 사용하고 화면·로그·예외에 절대 남기지 않는다.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, TypeVar

CONSUMER = "전자신고"

# 계층 3 표준 종료 코드 (jhvault.port와 동일)
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CANCELLED = 2
EXIT_NEED_LOGIN = 3
EXIT_AUTH_BLOCKED = 4

STORE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "yangdoseoksa" / "hometax_credentials.json"

_ID_KEYS = ("아이디", "id", "userid", "user")
_PW_KEYS = ("비밀번호", "비번", "pw", "password", "pass")

_MASK_TOKEN = "***"
_RRN_PATTERN = re.compile(r"(?<!\d)\d{6}[-\s]?[1-8]\d{6}(?!\d)")
_KV_SECRET_PATTERN = re.compile(
    r"""(?i)(["']?(?:password|passwd|pwd|user_pw|cert_pw|cert_password|secret|token|"""
    r"""비밀번호|비번|인증서암호|인증서비밀번호|주민번호|주민등록번호)"""
    r"""["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,&;}\]]+)"""
)

_T = TypeVar("_T")


class NeedLoginError(FileNotFoundError):
    """금고와 구형 저장소 모두에 로그인 정보가 없을 때 발생한다(종료 코드 3)."""

    exit_code = EXIT_NEED_LOGIN

    def __init__(self, item_ref: str = "hometax", message: str = "") -> None:
        self.item_ref = item_ref
        super().__init__(
            message or "저장된 홈택스 로그인 정보가 없습니다. 「홈택스 로그인 설정」에서 등록하세요."
        )


class AuthBlockedCredentialError(RuntimeError):
    """직전 비밀번호 거절로 잠금 방지 상태일 때 발생한다(종료 코드 4)."""

    exit_code = EXIT_AUTH_BLOCKED

    def __init__(self, item_ref: str = "hometax", message: str = "") -> None:
        self.item_ref = item_ref
        super().__init__(
            message
            or (
                f"'{item_ref}' 항목이 직전 비밀번호 거절로 잠금 방지 중입니다. "
                "자동 재시도하지 않습니다. 로그인 금고에서 비밀번호를 확인한 뒤 다시 저장하세요."
            )
        )


class AuthRejectedError(RuntimeError):
    """로그인·인증서 서명 도중 비밀번호 거절 안내가 감지되었을 때 발생한다."""

    exit_code = EXIT_AUTH_BLOCKED

    def __init__(self, item_ref: str, message: str) -> None:
        self.item_ref = item_ref
        super().__init__(message)


class _FallbackMasker:
    """``jhvault`` 미설치 환경에서도 비밀 원문 유출을 차단하는 폴백 가리개."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: set[str] = set()

    def add(self, value: str) -> None:
        if not isinstance(value, str) or not value.strip():
            return
        with self._lock:
            self._secrets.add(value)
            escaped = json.dumps(value, ensure_ascii=False)[1:-1]
            if escaped != value and escaped.strip():
                self._secrets.add(escaped)

    def clear(self) -> None:
        with self._lock:
            self._secrets.clear()

    def mask(self, text: str) -> str:
        if not text:
            return text
        masked = str(text)
        with self._lock:
            ordered = sorted(self._secrets, key=len, reverse=True)
        for secret in ordered:
            if secret in masked:
                masked = masked.replace(secret, _MASK_TOKEN)
        masked = _RRN_PATTERN.sub(_MASK_TOKEN, masked)
        masked = _KV_SECRET_PATTERN.sub(rf"\1{_MASK_TOKEN}", masked)
        return masked


_FALLBACK_MASKER = _FallbackMasker()


class _FallbackSecret:
    """``jhvault`` 미설치 환경에서도 ``Secret.use()`` 계약을 유지하는 래퍼."""

    __slots__ = ("_reveal", "_length")

    def __init__(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("Secret 값은 문자열이어야 합니다.")
        captured = value
        register_secret(captured)

        def _reveal() -> str:
            return captured

        object.__setattr__(self, "_reveal", _reveal)
        object.__setattr__(self, "_length", len(captured))

    def use(self, fn: Callable[[str], _T]) -> _T:
        return fn(self._reveal())

    def __len__(self) -> int:
        return self._length

    def __bool__(self) -> bool:
        return self._length > 0

    def __str__(self) -> str:
        return _MASK_TOKEN

    def __repr__(self) -> str:
        return f"Secret({_MASK_TOKEN!r})"

    def __format__(self, format_spec: str) -> str:
        return format(_MASK_TOKEN, format_spec)


@dataclass(frozen=True)
class HometaxCredentials:
    """홈택스 아이디·비밀번호·인증서 비밀번호(출처 항목명 포함) 묶음.

    비밀 값은 ``Secret`` 객체로만 보관하며 ``repr``/``str``에 원문이 나오지 않는다.
    기존 ``user_id, password = credentials.load()`` 호출과의 호환을 위해 2개 언패킹을 지원한다.
    """

    user_id: str
    password: Any = field(repr=False)
    cert_password: Any = field(repr=False)
    cert_source: str = "hometax"
    source: str = "vault"
    vault: Any = field(default=None, repr=False, compare=False)

    def __iter__(self) -> Iterator[Any]:
        yield self.user_id
        yield self.password

    def use_password(self, fn: Callable[[str], _T]) -> _T:
        return use_secret(self.password, fn)

    def use_cert_password(self, fn: Callable[[str], _T]) -> _T:
        return use_secret(self.cert_password, fn)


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


def _wrap_secret(raw: str, jhv: ModuleType | None = None) -> Any:
    register_secret(raw)
    mod = jhv if jhv is not None else sys.modules.get("jhvault")
    secret_cls = getattr(mod, "Secret", None) if mod is not None else None
    if secret_cls is not None:
        return secret_cls(raw)
    return _FallbackSecret(raw)


def use_secret(value: Any, fn: Callable[[str], _T]) -> _T:
    """``Secret`` 객체면 ``use()``로, 문자열이면 마스킹 등록 후 ``fn``에 전달한다."""
    use_fn = getattr(value, "use", None)
    if callable(use_fn):
        return use_fn(fn)
    text = str(value)
    register_secret(text)
    return fn(text)


def register_secret(value: Any) -> None:
    """프로세스 가리개(``jhvault.masker`` + 폴백 가리개)에 비밀 값을 등록한다."""
    if value is None:
        return
    if isinstance(value, str):
        _FALLBACK_MASKER.add(value)
    mod = sys.modules.get("jhvault")
    get_masker = getattr(mod, "get_process_masker", None) if mod is not None else None
    if callable(get_masker):
        try:
            get_masker().register(value)
        except Exception:
            pass


def mask_text(text: str) -> str:
    """``jhvault.SecretMasker``와 폴백 가리개로 로그·예외 문자열의 비밀 원문을 가린다."""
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
    return _FALLBACK_MASKER.mask(masked)


def reset_fallback_masker() -> None:
    """테스트 정리용 폴백 가리개 초기화."""
    _FALLBACK_MASKER.clear()


def _protect(text: str) -> str:
    try:
        import win32crypt

        blob = win32crypt.CryptProtectData(text.encode("utf-8"), "hometax", None, None, None, 0)
        return "dpapi:" + base64.b64encode(blob).decode()
    except ImportError:
        jhv = _load_jhvault_module()
        if jhv is not None:
            backend = jhv.WindowsDpapi()
            if backend.available():
                blob = backend.protect(text.encode("utf-8"), None)
                return "dpapi:" + base64.b64encode(blob).decode()
        raise


def _unprotect(token: str) -> str:
    if not token.startswith("dpapi:"):
        raise ValueError("암호화되지 않은 값은 읽지 않습니다.")
    raw = base64.b64decode(token[6:])
    try:
        import win32crypt

        return win32crypt.CryptUnprotectData(raw, None, None, None, 0)[1].decode("utf-8")
    except ImportError:
        jhv = _load_jhvault_module()
        if jhv is not None:
            backend = jhv.WindowsDpapi()
            if backend.available():
                return backend.unprotect(raw, None).decode("utf-8")
        raise


def parse_text(text: str) -> tuple[str, str]:
    """'아이디: x' / '비밀번호: y' 꼴을 먼저 찾고, 없으면 빈 줄을 뺀 첫 두 줄을 쓴다."""
    found: dict[str, str] = {}
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        match = re.match(r"^\s*([^:：=]+?)\s*[:：=]\s*(\S.*?)\s*$", line)
        if not match:
            continue
        key = match.group(1).replace(" ", "").lower()
        if any(k in key for k in _PW_KEYS):
            found.setdefault("pw", match.group(2))
        elif any(k in key for k in _ID_KEYS):
            found.setdefault("id", match.group(2))
    if "id" in found and "pw" in found:
        return found["id"], found["pw"]
    if len(lines) >= 2 and not found:
        return lines[0], lines[1]
    raise ValueError("아이디·비밀번호를 찾지 못했습니다. '아이디: …' / '비밀번호: …' 두 줄로 적어 주세요.")


def enable_hometax_compat(
    vault: Any = None,
    *,
    sync_now: bool = True,
    consumer: str = CONSUMER,
) -> Any | None:
    """``(저장)\\홈택스 조회`` 무수정 호환을 위해 금고의 홈택스 호환 사본 옵션을 안전하게 켠다.

    V3 소유권 보호 규칙에 따라 기존 옛 파일이 금고 미소유일 때는 삭제하지 않는다.
    """
    jhv = _load_jhvault_module()
    active_vault = vault if vault is not None else open_vault()
    if jhv is None or active_vault is None:
        return None
    return jhv.set_hometax_compat_enabled(
        active_vault,
        True,
        sync_now=sync_now,
        consumer=consumer,
    )


def sync_hometax_compat(vault: Any = None, *, consumer: str = CONSUMER) -> Any | None:
    """홈택스 호환 사본 동기화를 실행한다(옵션이 켜져 있을 때만 동기화)."""
    jhv = _load_jhvault_module()
    active_vault = vault if vault is not None else open_vault()
    if jhv is None or active_vault is None:
        return None
    return jhv.sync_hometax_compat(active_vault, consumer=consumer)


def report_login(
    item_ref: str = "hometax",
    *,
    ok: bool,
    reason: str = "",
    vault: Any = None,
    consumer: str = CONSUMER,
) -> Any | None:
    """로그인·인증서 서명 결과를 공통 금고에 보고한다(``auth_rejected`` 시 전체 프로그램 잠금 공유)."""
    active_vault = vault if vault is not None else open_vault()
    if active_vault is None:
        return None
    target_ref = item_ref if item_ref and item_ref != "legacy" else "hometax"
    try:
        return active_vault.report_login(target_ref, ok=ok, reason=reason, consumer=consumer)
    except Exception:
        return None


def _mask_user_id(user_id: str) -> str:
    head = 1 if len(user_id) <= 3 else 2
    return user_id[:head] + "*" * max(len(user_id) - head, 0)


def save_from_file(path: Path, *, vault: Any = None, consumer: str = CONSUMER) -> str:
    """(구형 호환) 평문 txt 파일에서 아이디·비밀번호를 읽어 공통 금고에 저장하고 호환 사본을 동기화한다.

    권장 경로는 「홈택스 로그인 설정」 공통 로그인 금고 카드 창이다. 원본 txt 파일은 수정·삭제하지 않는다.
    """
    text = path.read_bytes()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            decoded = text.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("파일 인코딩을 읽지 못했습니다(UTF-8·CP949).")
    user_id, password = parse_text(decoded)
    register_secret(password)

    active_vault = vault if vault is not None else open_vault()
    if active_vault is not None and active_vault.available():
        active_vault.save(
            "hometax",
            {"user_id": user_id, "password": password},
            consumer=consumer,
        )
        enable_hometax_compat(active_vault, sync_now=True, consumer=consumer)
        return _mask_user_id(user_id)

    store = _validate_store_path(STORE)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"id": _protect(user_id), "pw": _protect(password)}), encoding="utf-8")
    return _mask_user_id(user_id)


def _is_error_type(exc: BaseException, jhv: ModuleType | None, name: str) -> bool:
    if jhv is not None:
        cls = getattr(jhv, name, None)
        if isinstance(cls, type) and isinstance(exc, cls):
            return True
    return type(exc).__name__ == name


def _load_from_legacy(
    *,
    vault: Any = None,
    jhv: ModuleType | None = None,
) -> HometaxCredentials | None:
    store = _validate_store_path(STORE)
    if not store.is_file():
        return None
    data = json.loads(store.read_text(encoding="utf-8"))
    user_id = _unprotect(data["id"])
    raw_pw = _unprotect(data["pw"])
    pw_secret = _wrap_secret(raw_pw, jhv)

    cert_token = data.get("cert_pw") or data.get("cert_password")
    if isinstance(cert_token, str) and cert_token:
        raw_cert_pw = _unprotect(cert_token)
        cert_secret = _wrap_secret(raw_cert_pw, jhv)
    else:
        cert_secret = pw_secret

    return HometaxCredentials(
        user_id=user_id,
        password=pw_secret,
        cert_password=cert_secret,
        cert_source="hometax",
        source="legacy",
        vault=vault,
    )


def load(*, vault: Any = None, consumer: str = CONSUMER, vault_only: bool = False) -> HometaxCredentials:
    """홈택스 로그인 정보를 공통 금고 우선으로 읽고, 미등록 시 구형 DPAPI 파일로 폴백한다.

    - 인증서 비밀번호는 ``resolve_hometax_cert_password`` 순서
      (``hometax.cert_password → cert → hometax.password``)와 출처 항목명을 보존한다.
    - ``hometax`` 또는 참조한 ``cert``가 ``AUTH_BLOCKED`` 상태면 구형 파일로 폴백하지 않고
      즉시 ``AuthBlockedCredentialError``(종료 코드 4)를 발생시킨다.
    - 금고와 구형 파일 모두 없으면 ``NeedLoginError``(종료 코드 3)를 발생시킨다.
    """
    jhv = _load_jhvault_module()
    active_vault = vault if vault is not None else open_vault()
    if active_vault is not None:
        try:
            item = active_vault.open("hometax", consumer=consumer)
        except Exception as exc:
            if _is_error_type(exc, jhv, "AuthBlockedError"):
                ref = getattr(exc, "item_ref", "hometax")
                raise AuthBlockedCredentialError(ref, mask_text(str(exc))) from None
            if _is_error_type(exc, jhv, "NotRegisteredError"):
                item = None
            elif _is_error_type(exc, jhv, "VaultCorruptedError"):
                raise RuntimeError(mask_text(str(exc))) from None
            else:
                raise
        if item is not None:
            try:
                resolved = active_vault.resolve_hometax_cert_password("hometax", consumer=consumer)
            except Exception as exc:
                if _is_error_type(exc, jhv, "AuthBlockedError"):
                    ref = getattr(exc, "item_ref", "cert")
                    raise AuthBlockedCredentialError(ref, mask_text(str(exc))) from None
                if _is_error_type(exc, jhv, "VaultCorruptedError"):
                    raise RuntimeError(mask_text(str(exc))) from None
                raise
            return HometaxCredentials(
                user_id=item.text("user_id"),
                password=item.secret("password"),
                cert_password=resolved.secret,
                cert_source=resolved.source,
                source="vault",
                vault=active_vault,
            )

    if vault_only:
        raise NeedLoginError("hometax")
    legacy = _load_from_legacy(vault=active_vault, jhv=jhv)
    if legacy is not None:
        return legacy

    raise NeedLoginError("hometax")
