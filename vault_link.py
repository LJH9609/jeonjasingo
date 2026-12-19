"""다른 프로그램이 별도 설치 없이 ``jhvault``(로그인 금고)를 불러 쓰는 경량 연결 파일(원본).

찾는 순서:
1. 환경변수 ``JHVAULT_HOME`` (시험·특수 배치·사용자 폴더 밖 배치용)
2. 현재 위치(또는 exe 위치)에서 위로 올라가며 ``라이브러리/로그인금고/jhvault`` 탐색
3. 없으면 ``공통설정/내부/jhvault`` 탐색

2·3의 위로 찾기는 **현재 사용자 폴더(예: ``C:\\Users\\<사용자>``) 안에서만** 한다.
깃허브 동기화 폴더(``바탕 화면\\깃허브``)도 이 안에 있다. 드라이브 맨 위(``C:\\``)나
사용자 폴더 밖은 보지 않는다. 시작 위치가 사용자 폴더 밖이면 아무것도 찾지 않는다.

찾은 ``jhvault`` 코드를 실행하기 전에 폴더·파일의 주인이 현재 사용자인지, 다른 계정이
고칠 수 없는지(Windows ACL) 확인한다. 하나라도 어긋나면 실행하지 않고
``VaultUntrustedError``를 낸다. 같은 확인 도우미(``untrusted_reason``·``trusted_parents``)를
``jhvault.migrate``의 옛 저장 가져오기도 함께 쓴다.

``sys.path``를 수정하지 않고 ``importlib``로 ``jhvault`` 패키지만 직접 불러온다.
"""

from __future__ import annotations

import importlib.util
import os
import stat
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

VAULT_HOME_ENV = "JHVAULT_HOME"
VAULT_DISABLE_ENV = "JHVAULT_DISABLE"
NOT_FOUND_MESSAGE = (
    "로그인 금고가 이 PC에 없습니다. 도구연결 「받기·올리기」로 받아 주세요."
)
OUTSIDE_PROFILE_MESSAGE = (
    NOT_FOUND_MESSAGE
    + " (사용자 폴더 밖에서 실행해 금고를 찾지 않았습니다. 필요하면 JHVAULT_HOME으로 위치를 지정해 주세요.)"
)


class VaultNotFoundError(ImportError):
    """이 PC에서 ``jhvault`` 패키지를 찾지 못했을 때 발생한다."""


class VaultUntrustedError(VaultNotFoundError):
    """찾은 ``jhvault`` 폴더의 주인이 현재 사용자가 아니거나 다른 계정이 고칠 수 있어 실행을 거부했다."""


def is_disabled() -> bool:
    """``JHVAULT_DISABLE=1``로 금고 사용이 임시 비활성화됐는지 확인한다."""
    return os.environ.get(VAULT_DISABLE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------------------
# 공통 안전 확인 도우미 (vault_link 와 jhvault.migrate 가 함께 쓴다)
# ---------------------------------------------------------------------------


def trusted_root() -> Path | None:
    """위로 찾기를 허용하는 가장 바깥 폴더(현재 사용자 폴더)를 돌려준다."""
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        return None
    if home == Path(home.anchor):
        # 사용자 폴더를 알 수 없어 드라이브 맨 위가 나오면 위로 찾기를 하지 않는다.
        return None
    return home


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _same_or_within(path: Path, root: Path) -> bool:
    norm_path = Path(os.path.normcase(str(path)))
    norm_root = Path(os.path.normcase(str(root)))
    return _is_within(norm_path, norm_root)


def trusted_parents(anchor: str | os.PathLike[str]) -> tuple[Path, ...]:
    """``anchor``와 그 위 폴더 가운데 사용자 폴더 안(사용자 폴더 포함)인 것만 가까운 순서로 돌려준다.

    ``anchor``가 사용자 폴더 밖이면 빈 튜플이다. 드라이브 맨 위는 절대 들어가지 않는다.
    """
    root = trusted_root()
    if root is None:
        return ()
    start = Path(anchor).resolve()
    if not _same_or_within(start, root):
        return ()
    out: list[Path] = []
    for parent in (start, *start.parents):
        if not _same_or_within(parent, root):
            break
        out.append(parent)
    return tuple(out)


# 쓰기 권한으로 보는 접근 권한 비트(파일·폴더 공통).
_WRITE_MASK = (
    0x00000002  # FILE_WRITE_DATA / FILE_ADD_FILE
    | 0x00000004  # FILE_APPEND_DATA / FILE_ADD_SUBDIRECTORY
    | 0x00000040  # FILE_DELETE_CHILD
    | 0x00010000  # DELETE
    | 0x00040000  # WRITE_DAC
    | 0x00080000  # WRITE_OWNER
    | 0x10000000  # GENERIC_ALL
    | 0x40000000  # GENERIC_WRITE
)

# 현재 사용자 말고 쓰기 권한이 있어도 되는 계정(이미 PC 전체를 다룰 수 있는 계정).
_TRUSTED_WRITER_SIDS = frozenset(
    {
        "S-1-5-18",  # SYSTEM
        "S-1-5-32-544",  # BUILTIN\Administrators
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # TrustedInstaller
        "S-1-3-0",  # CREATOR OWNER (주인=현재 사용자일 때만 의미)
        "S-1-3-4",  # OWNER RIGHTS (주인=현재 사용자일 때만 의미)
    }
)

_ACCESS_ALLOWED_TYPES = {0x0, 0x9}  # ACCESS_ALLOWED_ACE, ACCESS_ALLOWED_CALLBACK_ACE
_OTHER_ALLOWED_TYPES = {0x4, 0x5, 0xB}  # 복합·객체 허용 ACE(파일에는 보통 없음): 알 수 없으므로 거부
_INHERIT_ONLY_ACE = 0x08


class _WinSecurityError(OSError):
    pass


def _win_api() -> Any:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi32.GetAce.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetAce.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return ctypes, wintypes, advapi32, kernel32


def _win_sid_to_str(api: Any, psid: int) -> str:
    ctypes, wintypes, advapi32, kernel32 = api
    out = wintypes.LPWSTR()
    if not advapi32.ConvertSidToStringSidW(psid, ctypes.byref(out)):
        raise _WinSecurityError(ctypes.get_last_error(), "SID를 글자로 바꾸지 못했습니다.")
    try:
        return str(out.value)
    finally:
        kernel32.LocalFree(ctypes.cast(out, ctypes.c_void_p))


def _win_current_user_sid(api: Any) -> str:
    ctypes, wintypes, advapi32, kernel32 = api
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise _WinSecurityError(ctypes.get_last_error(), "현재 사용자 정보를 읽지 못했습니다.")
    try:
        needed = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        if needed.value == 0:
            raise _WinSecurityError(ctypes.get_last_error(), "현재 사용자 정보를 읽지 못했습니다.")
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(token, 1, buf, needed, ctypes.byref(needed)):
            raise _WinSecurityError(ctypes.get_last_error(), "현재 사용자 정보를 읽지 못했습니다.")
        psid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        return _win_sid_to_str(api, psid)
    finally:
        kernel32.CloseHandle(token)


def _win_security(api: Any, path: Path) -> tuple[str, list[tuple[int, int, int, str]] | None]:
    """(주인 SID, [(ACE 종류, ACE 깃발, 권한, SID)] 또는 DACL 없음이면 None)을 돌려준다."""
    ctypes, wintypes, advapi32, kernel32 = api
    owner = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    sd = ctypes.c_void_p()
    # SE_FILE_OBJECT=1, OWNER_SECURITY_INFORMATION(1) | DACL_SECURITY_INFORMATION(4)
    rc = advapi32.GetNamedSecurityInfoW(
        str(path), 1, 0x1 | 0x4, ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(sd)
    )
    if rc != 0:
        raise _WinSecurityError(rc, "보안 정보를 읽지 못했습니다.")
    try:
        if not owner.value:
            raise _WinSecurityError(0, "주인 정보가 없습니다.")
        owner_sid = _win_sid_to_str(api, owner.value)
        if not dacl.value:
            return owner_sid, None
        ace_count = ctypes.c_uint16.from_address(dacl.value + 4).value
        aces: list[tuple[int, int, int, str]] = []
        for index in range(ace_count):
            pace = ctypes.c_void_p()
            if not advapi32.GetAce(dacl.value, index, ctypes.byref(pace)):
                raise _WinSecurityError(ctypes.get_last_error(), "권한 목록을 읽지 못했습니다.")
            ace_type = ctypes.c_ubyte.from_address(pace.value).value
            ace_flags = ctypes.c_ubyte.from_address(pace.value + 1).value
            mask = ctypes.c_uint32.from_address(pace.value + 4).value
            sid = _win_sid_to_str(api, pace.value + 8) if ace_type in _ACCESS_ALLOWED_TYPES else ""
            aces.append((ace_type, ace_flags, mask, sid))
        return owner_sid, aces
    finally:
        kernel32.LocalFree(sd)


def _win_untrusted_reason(api: Any, user_sid: str, path: Path) -> str | None:
    try:
        owner_sid, aces = _win_security(api, path)
    except OSError:
        return f"{path} 의 주인·권한 정보를 읽지 못했습니다"
    if owner_sid != user_sid:
        return f"{path} 의 주인이 현재 사용자가 아닙니다(주인 {owner_sid})"
    if aces is None:
        return f"{path} 에 권한 목록(DACL)이 없어 누구나 고칠 수 있습니다"
    for ace_type, ace_flags, mask, sid in aces:
        if ace_flags & _INHERIT_ONLY_ACE:
            continue
        if ace_type in _OTHER_ALLOWED_TYPES and mask & _WRITE_MASK:
            return f"{path} 에 알 수 없는 형식의 쓰기 허용 권한이 있습니다"
        if ace_type not in _ACCESS_ALLOWED_TYPES or not (mask & _WRITE_MASK):
            continue
        if sid == user_sid or sid in _TRUSTED_WRITER_SIDS:
            continue
        return f"{path} 을(를) 다른 계정({sid})도 고칠 수 있습니다"
    return None


def _posix_untrusted_reason(path: Path) -> str | None:
    try:
        st = os.lstat(path)
    except OSError:
        return f"{path} 의 주인·권한 정보를 읽지 못했습니다"
    if st.st_uid != os.geteuid():
        return f"{path} 의 주인이 현재 사용자가 아닙니다(uid {st.st_uid})"
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return f"{path} 을(를) 다른 계정도 고칠 수 있습니다"
    return None


def _check_chain(paths: list[Path]) -> str | None:
    if os.name == "nt":
        try:
            api = _win_api()
            user_sid = _win_current_user_sid(api)
        except (OSError, AttributeError):
            return "현재 사용자 정보를 읽지 못해 안전 확인을 할 수 없습니다"
        for p in paths:
            reason = _win_untrusted_reason(api, user_sid, p)
            if reason:
                return reason
        return None
    for p in paths:
        reason = _posix_untrusted_reason(p)
        if reason:
            return reason
    return None


def untrusted_reason(target: str | os.PathLike[str], *, recursive: bool = False) -> str | None:
    """``target``을 믿고 쓰면 안 되는 이유를 돌려준다. 믿어도 되면 ``None``.

    확인 내용: ``target``과, ``target``이 사용자 폴더 안이면 그 사이 위 폴더들(사용자 폴더 자체는
    제외)이 모두 현재 사용자 소유이고 다른 계정에게 쓰기 권한이 없어야 한다. ``recursive=True``면
    ``target`` 폴더 안의 모든 파일·폴더도 확인한다.
    """
    path = Path(target).resolve()
    chain: list[Path] = [path]
    root = trusted_root()
    if root is not None and _same_or_within(path, root):
        for parent in path.parents:
            if not _same_or_within(parent, root) or os.path.normcase(str(parent)) == os.path.normcase(str(root)):
                break
            chain.append(parent)
    if recursive and path.is_dir():
        for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
            base = Path(dirpath)
            chain.extend(base / name for name in dirnames)
            chain.extend(base / name for name in filenames)
    return _check_chain(chain)


# ---------------------------------------------------------------------------
# 금고 찾기·불러오기
# ---------------------------------------------------------------------------


def _is_package_dir(candidate: Path) -> bool:
    return (candidate / "__init__.py").is_file()


def _resolve_anchor(start: str | os.PathLike[str] | None) -> Path:
    if start is not None:
        anchor = Path(start).resolve()
        if anchor.is_file():
            anchor = anchor.parent
        return anchor
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def find_vault_package(start: str | os.PathLike[str] | None = None) -> Path | None:
    """``jhvault`` 패키지 디렉터리를 찾아 돌려준다. 찾지 못하면 ``None``.

    ``JHVAULT_HOME``이 없으면 사용자 폴더 안에서만 위로 찾는다.
    """
    env_home = os.environ.get(VAULT_HOME_ENV, "").strip()
    if env_home:
        base = Path(env_home).expanduser().resolve()
        for candidate in (base / "jhvault", base):
            if candidate.name == "jhvault" and _is_package_dir(candidate):
                return candidate
        return None

    parents = trusted_parents(_resolve_anchor(start))
    if not parents:
        return None

    # 저장소 본체(로그인금고) 안에서 실행될 때만 현재 위치의 jhvault를 허용한다.
    if _is_package_dir(parents[0] / "jhvault"):
        return parents[0] / "jhvault"

    for parent in parents:
        for candidate in (
            parent / "라이브러리" / "로그인금고" / "jhvault",
            parent / "공통설정" / "내부" / "jhvault",
        ):
            if _is_package_dir(candidate):
                return candidate
    return None


def load_module(start: str | os.PathLike[str] | None = None) -> ModuleType:
    """``sys.path``를 건드리지 않고 ``jhvault`` 패키지를 불러 돌려준다."""
    pkg_dir = find_vault_package(start=start)
    if pkg_dir is None:
        if not os.environ.get(VAULT_HOME_ENV, "").strip() and not trusted_parents(_resolve_anchor(start)):
            raise VaultNotFoundError(OUTSIDE_PROFILE_MESSAGE)
        raise VaultNotFoundError(NOT_FOUND_MESSAGE)

    init_file = (pkg_dir / "__init__.py").resolve()
    existing = sys.modules.get("jhvault")
    if existing is not None and getattr(existing, "__file__", None):
        if Path(existing.__file__).resolve() == init_file:
            return existing

    reason = untrusted_reason(pkg_dir, recursive=True)
    if reason:
        raise VaultUntrustedError(
            f"로그인 금고를 불러오지 않았습니다: {reason}. "
            "남이 심어 둔 코드일 수 있어 실행하지 않습니다. 금고 폴더 위치와 권한을 확인해 주세요."
        )

    if existing is not None and getattr(existing, "__file__", None):
        for mod_name in [name for name in sys.modules if name == "jhvault" or name.startswith("jhvault.")]:
            sys.modules.pop(mod_name, None)

    spec = importlib.util.spec_from_file_location(
        "jhvault",
        str(init_file),
        submodule_search_locations=[str(pkg_dir.resolve())],
    )
    if spec is None or spec.loader is None:
        raise VaultNotFoundError(NOT_FOUND_MESSAGE)

    module = importlib.util.module_from_spec(spec)
    sys.modules["jhvault"] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        for mod_name in [
            name for name in sys.modules if name == "jhvault" or name.startswith("jhvault.")
        ]:
            sys.modules.pop(mod_name, None)
        raise
    return module


def load(
    *,
    vault_dir: str | os.PathLike[str] | None = None,
    start: str | os.PathLike[str] | None = None,
    **kwargs: Any,
) -> Any:
    """``jhvault``를 불러 ``Vault`` 인스턴스를 돌려준다."""
    mod = load_module(start=start)
    return mod.open_vault(vault_dir=vault_dir, **kwargs)
