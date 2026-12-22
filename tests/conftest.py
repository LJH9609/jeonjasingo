"""전자신고 테스트 공통 격리 가드 및 픽스처.

시험 중 실제 ``%LOCALAPPDATA%\\JHLoginVault`` 및 ``%LOCALAPPDATA%\\yangdoseoksa``
경로에 절대 접근하지 못하도록 원천 차단한다.
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import runtime_env
from hometax import credentials as hometax_credentials
from wetax import login as wetax_login

PROTECTED_LOCALAPPDATA_DIRS: tuple[str, ...] = (
    "JHLoginVault",
    "yangdoseoksa",
)


def _strip_win_extended_prefix(raw: str) -> str:
    if raw.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw[8:]
    if raw.startswith("\\\\?\\"):
        return raw[4:]
    return raw


def _normalize_for_guard(path: Path) -> Path:
    raw = _strip_win_extended_prefix(str(path))
    resolved = Path(raw).resolve()
    cleaned = _strip_win_extended_prefix(str(resolved))
    return Path(os.path.normcase(os.path.normpath(cleaned)))


def _real_localappdata_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return _normalize_for_guard(Path(base))
    return _normalize_for_guard(Path.home() / "AppData" / "Local")


# 테스트 시작 시점의 실제 PC 경로를 고정해 monkeypatch 후에도 원천 보호한다.
_INITIAL_LOCALAPPDATA_ROOT: Path = _real_localappdata_root()
_INITIAL_PROTECTED_DIRS: tuple[tuple[str, Path], ...] = tuple(
    (name, _normalize_for_guard(_INITIAL_LOCALAPPDATA_ROOT / name))
    for name in PROTECTED_LOCALAPPDATA_DIRS
)


def _is_inside(path: Path, parent: Path) -> bool:
    try:
        _normalize_for_guard(path).relative_to(_normalize_for_guard(parent))
        return True
    except ValueError:
        return False


def assert_not_real_protected_path(target: Path) -> None:
    """실제 사용자 금고(%LOCALAPPDATA%\\JHLoginVault) 및 %LOCALAPPDATA%\\yangdoseoksa 접근을 차단한다."""
    resolved = _normalize_for_guard(target)
    for name, real_dir in _INITIAL_PROTECTED_DIRS:
        if resolved == real_dir or _is_inside(resolved, real_dir):
            raise RuntimeError(
                f"테스트가 실제 보호 경로(%LOCALAPPDATA%\\{name})에 접근하려 해 즉시 차단했습니다."
            )


def _guard_jhvault_module() -> None:
    link = hometax_credentials._import_vault_link()
    if link is None or link.find_vault_package() is None:
        return
    try:
        jhv = link.load_module()
    except Exception:
        return

    import jhvault.compat as compat_mod  # type: ignore[import-not-found]
    import jhvault.migrate as migrate_mod  # type: ignore[import-not-found]
    import jhvault.store as store_mod  # type: ignore[import-not-found]

    orig_resolve = store_mod.resolve_vault_dir
    if not getattr(orig_resolve, "_jeonjasingo_test_guarded", False):

        def _guarded_resolve(vault_dir: Any = None) -> Path:
            resolved = orig_resolve(vault_dir)
            assert_not_real_protected_path(resolved)
            return resolved

        _guarded_resolve._jeonjasingo_test_guarded = True  # type: ignore[attr-defined]
        store_mod.resolve_vault_dir = _guarded_resolve
        jhv.resolve_vault_dir = _guarded_resolve

    orig_compat = compat_mod._validate_target_path
    if not getattr(orig_compat, "_jeonjasingo_test_guarded", False):

        def _guarded_compat(target: Path) -> Path:
            resolved = orig_compat(target)
            assert_not_real_protected_path(resolved)
            return resolved

        _guarded_compat._jeonjasingo_test_guarded = True  # type: ignore[attr-defined]
        compat_mod._validate_target_path = _guarded_compat

    orig_legacy = migrate_mod._validate_legacy_path
    if not getattr(orig_legacy, "_jeonjasingo_test_guarded", False):

        def _guarded_legacy(target: Path) -> Path:
            resolved = orig_legacy(target)
            assert_not_real_protected_path(resolved)
            return resolved

        _guarded_legacy._jeonjasingo_test_guarded = True  # type: ignore[attr-defined]
        migrate_mod._validate_legacy_path = _guarded_legacy


def pytest_configure(config: pytest.Config) -> None:
    """테스트 수집 전부터 실제 %LOCALAPPDATA% 보호 경로 접근을 원천 차단한다."""
    for env_key in (
        "JHVAULT_DIR",
        "JHVAULT_HOMETAX_COMPAT_PATH",
        "JHVAULT_LEGACY_LOCALAPPDATA",
    ):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            assert_not_real_protected_path(Path(env_val))

    def _guarded_store_path(target: Path) -> Path:
        assert_not_real_protected_path(target)
        return target

    hometax_credentials._validate_store_path = _guarded_store_path
    wetax_login._validate_store_path = _guarded_store_path
    _guard_jhvault_module()


class FakeDpapiBackend:
    """테스트 전용 결정적 가짜 DPAPI 백엔드."""

    _TAG = b"FAKEDPAPI1:"

    def __init__(self, *, key_salt: bytes = b"jeonjasingo-test") -> None:
        self._key_salt = key_salt
        self.protect_calls = 0
        self.unprotect_calls = 0

    def available(self) -> bool:
        return True

    def _keystream(self, entropy: bytes | None, length: int) -> bytes:
        seed = self._key_salt + b"|" + (entropy or b"")
        out = bytearray()
        counter = 0
        while len(out) < length:
            block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            out.extend(block)
            counter += 1
        return bytes(out[:length])

    def _mac(self, entropy: bytes | None, payload: bytes) -> bytes:
        return hashlib.sha256(self._key_salt + b"|mac|" + (entropy or b"") + b"|" + payload).digest()

    def protect(self, data: bytes, entropy: bytes | None) -> bytes:
        self.protect_calls += 1
        stream = self._keystream(entropy, len(data))
        xored = bytes(a ^ b for a, b in zip(data, stream))
        mac = self._mac(entropy, xored)
        return self._TAG + mac + xored

    def unprotect(self, data: bytes, entropy: bytes | None) -> bytes:
        self.unprotect_calls += 1
        if not data.startswith(self._TAG) or len(data) < len(self._TAG) + 32:
            raise RuntimeError("가짜 DPAPI 암호문 형식이 손상되었습니다.")
        rest = data[len(self._TAG) :]
        expected_mac = rest[:32]
        xored = rest[32:]
        if self._mac(entropy, xored) != expected_mac:
            raise RuntimeError("가짜 DPAPI 복호화 실패.")
        stream = self._keystream(entropy, len(xored))
        return bytes(a ^ b for a, b in zip(xored, stream))


@pytest.fixture(autouse=True)
def isolate_vault_and_legacy_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """모든 테스트에서 금고·구형 인증·호환 사본 경로를 임시 폴더로 완전 격리한다."""
    isolated_local = tmp_path / "isolated_localappdata"
    isolated_vault = tmp_path / "isolated_vault"
    monkeypatch.setenv("LOCALAPPDATA", str(isolated_local))
    monkeypatch.setenv("JHVAULT_DIR", str(isolated_vault))
    monkeypatch.setenv("JHVAULT_LEGACY_LOCALAPPDATA", str(isolated_local))
    monkeypatch.delenv("JHVAULT_HOMETAX_COMPAT_PATH", raising=False)
    monkeypatch.delenv("JHVAULT_DISABLE", raising=False)
    monkeypatch.setattr(
        hometax_credentials,
        "STORE",
        isolated_local / "yangdoseoksa" / "hometax_credentials.json",
    )
    monkeypatch.setattr(
        wetax_login,
        "STORE",
        isolated_local / "yangdoseoksa" / "wetax_credentials.json",
    )

    def _reset_maskers() -> None:
        hometax_credentials.reset_fallback_masker()
        jhv = hometax_credentials._load_jhvault_module()
        if jhv is not None and hasattr(jhv, "reset_process_masker"):
            jhv.reset_process_masker()

    _reset_maskers()
    yield isolated_vault
    _reset_maskers()


@pytest.fixture
def real_jhvault(isolate_vault_and_legacy_env: Path) -> Any:
    """실제 ``jhvault`` 패키지가 PC에 있을 때 격리된 ``Vault`` 인스턴스를 제공한다."""
    jhv = hometax_credentials._load_jhvault_module()
    if jhv is None:
        pytest.skip("이 환경에 로그인 금고(jhvault) 저장소가 없어 실제 금고 연동 시험을 건너뜁니다.")
    return jhv.Vault(isolate_vault_and_legacy_env, backend=FakeDpapiBackend())


# --- 제출 잠금·인증서 확인(2026-12-18): 시험 중에는 실제 Windows 확인 창을 절대 띄우지 않는다 ---
import submit_guard  # noqa: E402
from submit_guard import certificate as _certificate  # noqa: E402


@pytest.fixture(autouse=True)
def confirm_window(monkeypatch, tmp_path):
    """사용자 확인 창 대역. 기본 답은 「아니요」(막는 쪽). 묻는 내용은 asked에 남는다.
    인증서는 빈 NPKI·시험 폴더의 확인 기록을 쓴다."""
    state = {"answer": False, "asked": []}

    def fake(title, text):
        state["asked"].append((title, text))
        return state["answer"]
    monkeypatch.setattr(submit_guard, "ask_user", fake)
    monkeypatch.setattr(_certificate, "npki_roots", lambda: [])
    monkeypatch.setattr(_certificate, "store_path", lambda: tmp_path / "cert_confirmed.json")
    return state


@pytest.fixture
def user_says_yes(confirm_window):
    """사용자가 확인 창에서 「예」를 누른 경우."""
    confirm_window["answer"] = True
    return confirm_window


@pytest.fixture(autouse=True)
def _browser_env_is_this_python(request, monkeypatch):
    """창 시험은 전용 환경(.venv) 점검을 지금 파이썬으로 통과한 것으로 둔다(리눅스 CI에는 .venv가 없다).
    점검 자체는 tests/test_runtime_env.py가 진짜 함수로 본다."""
    if request.module.__name__ != "test_runtime_env":
        monkeypatch.setattr(runtime_env, "browser_python", lambda: sys.executable)
