"""위택스 전용 Chrome 실행(Playwright launch_persistent_context) 및 Python 실행 경로 도우미.

원격 디버깅 포트(--remote-debugging-port)로 Chrome을 띄우면 위택스 보안프로그램
(CrossEX/KeySharp)이 응답하지 않으므로(3~5차 실측), 지방세 프로그램과 동일하게
Playwright의 `launch_persistent_context(channel="chrome", headless=False)`로
전용 프로필(`%LOCALAPPDATA%\\yangdoseoksa\\wetax-chrome`)을 직접 연다(6·9차 실측).
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

HEADLESS_BLOCKED_MESSAGE = "화면 모드 전체 검증이 끝나지 않아 헤드리스 실행을 허용하지 않습니다."
PROFILE_LOCKED_MESSAGE = (
    "위택스 전용 Chrome 프로필이 이미 사용 중이거나 실행하지 못했습니다. "
    "열려 있는 위택스 전용 Chrome 창을 모두 닫은 뒤 다시 실행하세요."
)
WETAX_HOME_URL = "https://www.wetax.go.kr/"
WETAX_LOGIN_URL = "https://www.wetax.go.kr/login.do"
_REEXEC_GUARD_ENV = "WETAX_NO_REEXEC"


def profile_dir() -> Path:
    """위택스 전용 Chrome 프로필 경로(`%LOCALAPPDATA%\\yangdoseoksa\\wetax-chrome`)."""
    base = os.environ.get("LOCALAPPDATA", "").strip()
    root = Path(base) if base else Path.home()
    return root / "yangdoseoksa" / "wetax-chrome"


def launch_options() -> dict[str, Any]:
    """지방세 프로그램과 동일한 설치 Chrome 직접 실행 옵션(디버그 포트 없음)."""
    return {
        "channel": "chrome",
        "headless": False,
        "args": ["--start-maximized"],
        "no_viewport": True,
    }


def _is_profile_lock_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    markers = (
        "processsingleton",
        "singletonlock",
        "user data directory is already in use",
        "target page, context or browser has been closed",
        "browser has been closed",
        "exitcode=21",
    )
    return any(marker in text for marker in markers)


def launch_context(playwright: Any, *, profile: Path | None = None, headless: bool = False) -> Any:
    """디버그 포트 없이 위택스 전용 Chrome persistent context를 연다."""
    if headless:
        raise ValueError(HEADLESS_BLOCKED_MESSAGE)
    target_profile = Path(profile) if profile is not None else profile_dir()
    target_profile.mkdir(parents=True, exist_ok=True)
    from submit_guard import playwright_lock

    playwright_lock.install()  # 제출 계열 단추 잠금(2026-12-18)
    try:
        return playwright.chromium.launch_persistent_context(
            str(target_profile),
            **launch_options(),
        )
    except Exception as exc:
        if _is_profile_lock_error(exc):
            raise RuntimeError(PROFILE_LOCKED_MESSAGE) from exc
        raise


def select_page(context: Any) -> Any:
    """컨텍스트에서 위택스 탭(없으면 첫 탭 또는 새 탭)을 돌려준다."""
    pages = list(getattr(context, "pages", None) or [])
    for page in reversed(pages):
        url = str(getattr(page, "url", "") or "")
        if url.startswith(WETAX_HOME_URL):
            return page
    if pages:
        return pages[0]
    return context.new_page()


@contextmanager
def wetax_page(*, profile: Path | None = None, headless: bool = False):
    """위택스 전용 Chrome persistent context의 페이지를 열고 종료 시 정리한다."""
    if headless:
        raise ValueError(HEADLESS_BLOCKED_MESSAGE)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        context = launch_context(playwright, profile=profile, headless=headless)
        try:
            yield select_page(context)
        finally:
            try:
                context.close()
            except Exception:
                pass


def _has_local_modules(modules: tuple[str, ...]) -> bool:
    return all(importlib.util.find_spec(name) is not None for name in modules)


def _probe_python(cmd: list[str], modules: tuple[str, ...]) -> str | None:
    imports = ", ".join(modules)
    code = f"import sys, {imports}; print(sys.executable)"
    try:
        done = subprocess.run(
            [*cmd, "-c", code],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    resolved = done.stdout.strip()
    return resolved or None


def _python_candidates() -> list[list[str]]:
    """pywinauto가 설치된 Windows Python 후보(우선순위 순)."""
    candidates: list[list[str]] = []
    py_launcher = shutil.which("py")
    if py_launcher:
        candidates.append([py_launcher, "-3.12"])
        candidates.append([py_launcher, "-3"])
    local = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    for path in (
        Path(local) / "Python" / "pythoncore-3.12-64" / "python.exe",
        Path(local) / "Programs" / "Python" / "Python312" / "python.exe",
        Path(program_files) / "Python312" / "python.exe",
        Path(r"C:\Python312\python.exe"),
    ):
        if path.is_file():
            candidates.append([str(path)])
    for name in ("python3.12", "python312"):
        exe = shutil.which(name)
        if exe:
            candidates.append([exe])
    return candidates


def _is_windows() -> bool:
    return os.name == "nt"


def _same_executable(first: str, second: str) -> bool:
    try:
        return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))
    except OSError:
        return os.path.normcase(first) == os.path.normcase(second)


@lru_cache(maxsize=16)
def resolve_python(
    preferred: str | None = None,
    *,
    require_playwright: bool = False,
    extra_modules: tuple[str, ...] = (),
) -> str:
    """Windows에서 `pywinauto`(+ 선택적으로 `playwright` 등)가 설치된 Python 실행 파일 경로를 찾는다.

    비-Windows 환경이거나 적합한 다른 Python을 찾지 못하면 `preferred` 또는 `sys.executable`을 돌려준다.
    """
    fallback = preferred or sys.executable
    if not _is_windows():
        return fallback

    base: tuple[str, ...] = ("pywinauto", "win32gui", "playwright") if require_playwright else ("pywinauto", "win32gui")
    modules = base + tuple(extra_modules)

    if _same_executable(fallback, sys.executable):
        if _has_local_modules(modules):
            return sys.executable
    else:
        probed = _probe_python([fallback], modules)
        if probed:
            return probed

    seen: set[str] = {os.path.normcase(fallback)}
    for cmd in _python_candidates():
        key = os.path.normcase(" ".join(cmd))
        if key in seen:
            continue
        seen.add(key)
        probed = _probe_python(cmd, modules)
        if probed:
            return probed
    return fallback


def reexec_if_needed(
    module_name: str,
    argv: list[str],
    *,
    require_playwright: bool = False,
    extra_modules: tuple[str, ...] = (),
) -> int | None:
    """현재 Python에 필요 모듈이 없으면 해당 모듈이 모두 설치된 Python(예: 3.12)으로 한 번만 재실행한다."""
    if not _is_windows() or os.environ.get(_REEXEC_GUARD_ENV):
        return None
    base: tuple[str, ...] = ("pywinauto", "win32gui", "playwright") if require_playwright else ("pywinauto", "win32gui")
    modules = base + tuple(extra_modules)
    if _has_local_modules(modules):
        return None

    target = resolve_python(sys.executable, require_playwright=require_playwright, extra_modules=extra_modules)
    if _same_executable(target, sys.executable):
        return None

    env = dict(os.environ)
    env[_REEXEC_GUARD_ENV] = "1"
    sys.stdout.flush()
    done = subprocess.run([target, "-u", "-m", module_name, *argv], env=env)
    return done.returncode
