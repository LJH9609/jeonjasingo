"""다른 프로그램이 별도 설치 없이 ``jhvault``(로그인 금고)를 불러 쓰는 경량 연결 파일(원본).

찾는 순서:
1. 환경변수 ``JHVAULT_HOME`` (시험·특수 배치용)
2. 현재 위치(또는 exe 위치)에서 위로 올라가며 ``라이브러리/로그인금고/jhvault`` 탐색
3. 없으면 ``공통설정/내부/jhvault`` 탐색

``sys.path``를 수정하지 않고 ``importlib``로 ``jhvault`` 패키지만 직접 불러온다.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

VAULT_HOME_ENV = "JHVAULT_HOME"
VAULT_DISABLE_ENV = "JHVAULT_DISABLE"
NOT_FOUND_MESSAGE = (
    "로그인 금고가 이 PC에 없습니다. 도구연결 「받기·올리기」로 받아 주세요."
)


class VaultNotFoundError(ImportError):
    """이 PC에서 ``jhvault`` 패키지를 찾지 못했을 때 발생한다."""


def is_disabled() -> bool:
    """``JHVAULT_DISABLE=1``로 금고 사용이 임시 비활성화됐는지 확인한다."""
    return os.environ.get(VAULT_DISABLE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _is_package_dir(candidate: Path) -> bool:
    return (candidate / "__init__.py").is_file()


def find_vault_package(start: str | os.PathLike[str] | None = None) -> Path | None:
    """``jhvault`` 패키지 디렉터리를 찾아 돌려준다. 찾지 못하면 ``None``."""
    env_home = os.environ.get(VAULT_HOME_ENV, "").strip()
    if env_home:
        base = Path(env_home).expanduser().resolve()
        for candidate in (base / "jhvault", base):
            if candidate.name == "jhvault" and _is_package_dir(candidate):
                return candidate
        return None

    if start is not None:
        anchor = Path(start).resolve()
        if anchor.is_file():
            anchor = anchor.parent
    elif getattr(sys, "frozen", False):
        anchor = Path(sys.executable).resolve().parent
    else:
        anchor = Path(__file__).resolve().parent

    # 저장소 본체(로그인금고) 안에서 실행될 때만 현재 위치의 jhvault를 허용한다.
    if _is_package_dir(anchor / "jhvault"):
        return anchor / "jhvault"

    for parent in (anchor, *anchor.parents):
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
        raise VaultNotFoundError(NOT_FOUND_MESSAGE)

    init_file = (pkg_dir / "__init__.py").resolve()
    existing = sys.modules.get("jhvault")
    if existing is not None and getattr(existing, "__file__", None):
        if Path(existing.__file__).resolve() == init_file:
            return existing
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
