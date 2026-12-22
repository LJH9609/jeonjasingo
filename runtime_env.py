"""브라우저 조작용 전용 환경(이 폴더의 `.venv`) 찾기·점검. 표준 라이브러리만 쓴다.

홈택스·위택스 조작(Playwright·pywin32·pywinauto 등, `requirements-browser.txt`)은 PC의 기본 파이썬이 아니라 화면과 같은
`.venv`에서 돈다(2026-12-23). 기본 파이썬에는 아무것도 설치하지 않는다. 환경이 없거나 패키지·판이 맞지 않으면 신고를
시작하기 전에 멈추고 무엇을 실행하면 되는지 알린다. 기본 파이썬으로 조용히 넘어가지 않는다.

`py -m hometax.login login`처럼 다른 파이썬으로 부른 명령은 `run_in_env`가 전용 환경으로 한 번 다시 실행한다
(다른 프로그램과 안내문이 `py -m …`으로 부르므로 그 명령은 그대로 둔다).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_DIR = ROOT / ".venv"
PYTHON = ENV_DIR / "Scripts" / "python.exe"
REQUIREMENTS = ROOT / "requirements-browser.txt"
SETUP = f'powershell -ExecutionPolicy Bypass -File "{ROOT / "setup.ps1"}"'
HOW = f"PowerShell에서 다음을 한 번 실행한 뒤 다시 하세요: {SETUP}"
_GUARD_ENV = "JEONJASINGO_IN_ENV"
_checked: list[str] = []


class EnvError(RuntimeError):
    """전용 환경이 없거나 맞지 않는다. 글은 사용자에게 그대로 보인다."""


def _key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def required(path: Path | None = None) -> list[tuple[str, str]]:
    """requirements-browser.txt의 (패키지, 판). `이름==판` 줄만 있다."""
    found = []
    for line in (path or REQUIREMENTS).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, _, version = line.partition("==")
            found.append((name.strip(), version.strip()))
    return found


def problems(path: Path | None = None) -> list[str]:
    """지금 이 파이썬에 없거나 판이 다른 패키지. 맞으면 빈 목록."""
    found = []
    for name, version in required(path):
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            found.append(f"{name} 없음(필요 {version})")
            continue
        if version and installed != version:
            found.append(f"{name} {installed}(필요 {version})")
    return found


def in_env() -> bool:
    """지금 이 파이썬이 전용 환경인가."""
    try:
        return os.path.samefile(sys.prefix, ENV_DIR)
    except OSError:
        return False


def _problems_of_env() -> list[str]:
    if in_env():
        return problems()
    try:
        done = subprocess.run([str(PYTHON), str(Path(__file__).resolve()), "check"], capture_output=True, text=True,
                              encoding="utf-8", timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise EnvError(f"브라우저 조작용 전용 환경(.venv)을 점검하지 못했습니다({exc}). {HOW}") from None
    lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    if done.returncode not in (0, 1) or (done.returncode == 1 and not lines):
        raise EnvError(f"브라우저 조작용 전용 환경(.venv)을 점검하지 못했습니다. {HOW}")
    return lines


def browser_python() -> str:
    """전용 환경의 python.exe 경로. 없거나 패키지·판이 맞지 않으면 EnvError(시작하지 않고 알릴 글)."""
    if _checked:
        return _checked[0]
    if not PYTHON.is_file():
        raise EnvError(f"브라우저 조작용 전용 환경(.venv)이 없습니다. 시작하지 않았습니다. {HOW}")
    found = _problems_of_env()
    if found:
        raise EnvError("전용 환경(.venv)의 패키지가 requirements-browser.txt와 맞지 않습니다: " + ", ".join(found)
                       + f". 시작하지 않았습니다. {HOW}")
    _checked.append(str(PYTHON))
    return _checked[0]


def run_in_env(module: str, argv: list[str]) -> int | None:
    """명령 진입점(`python -m 모듈`)의 맨 처음에 부른다. None이면 지금 파이썬이 전용 환경이니 그대로 진행한다.
    정수면 그것이 종료 코드다: 다른 파이썬으로 불렸으면 전용 환경으로 한 번 다시 실행한 결과이고, 전용 환경이
    없거나 맞지 않으면 `ERROR 사유`를 찍고 2를 돌려준다(아무 화면도 열기 전이다)."""
    try:
        python = browser_python()
    except EnvError as exc:
        print(f"ERROR {exc}", flush=True)
        return 2
    if in_env() or os.environ.get(_GUARD_ENV):
        return None
    sys.stdout.flush()
    return subprocess.run([python, "-u", "-m", module, *argv], env=dict(os.environ, **{_GUARD_ENV: "1"})).returncode


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:  # 다른 파이썬이 전용 환경을 점검할 때: 맞지 않는 것을 한 줄씩
        lines = problems()
        print("\n".join(lines))
        sys.exit(1 if lines else 0)
    sys.exit(2)
