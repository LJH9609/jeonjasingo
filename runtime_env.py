"""브라우저 조작용 전용 환경(이 폴더의 `.venv`) 찾기·점검. 표준 라이브러리만 쓴다.

홈택스·위택스 조작(Playwright·pywin32·pywinauto 등, `requirements-browser.txt`)은 PC의 기본 파이썬이 아니라 화면과 같은
`.venv`에서 돈다(2026-12-23). 기본 파이썬에는 아무것도 설치하지 않는다. 환경이 없거나 패키지·판이 맞지 않으면 신고를
시작하기 전에 멈추고 무엇을 실행하면 되는지 알린다. 기본 파이썬으로 조용히 넘어가지 않는다.

`py -m hometax.login login`처럼 다른 파이썬으로 부른 명령은 `run_in_env`가 전용 환경으로 한 번 다시 실행한다
(다른 프로그램과 안내문이 `py -m …`으로 부르므로 그 명령은 그대로 둔다). 부른 쪽 파이썬이 제한 시간·강제 종료로
끝나면 다시 실행한 쪽도 함께 끝난다(Windows 작업 개체). 그 명령이 따로 띄운 전용 Chrome은 전과 같이 남는다.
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
ENV_EXIT = 5  # 전용 환경이 없거나 맞지 않아 시작하지 않았을 때의 종료 코드(명령들의 0~4와 겹치지 않는다)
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
    broken = (f"브라우저 조작용 전용 환경(.venv)을 점검하지 못했습니다. 시작하지 않았습니다. {HOW} "
              "그래도 같으면 .venv 폴더를 지운 뒤 다시 실행하세요.")
    try:  # 점검하는 쪽은 UTF-8로 쓴다(아래 check). 부른 쪽의 PYTHONIOENCODING·콘솔 인코딩과 상관없이 같게 읽는다.
        done = subprocess.run([str(PYTHON), str(Path(__file__).resolve()), "check"], capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        raise EnvError(broken) from None
    lines = [line.strip() for line in done.stdout.decode("utf-8", "replace").splitlines() if line.strip()]
    if done.returncode not in (0, 1) or (done.returncode == 1 and not lines):
        raise EnvError(broken)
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


def _job_that_ends_with_me():
    """이 프로세스가 어떤 방식으로 끝나든(강제 종료 포함) 안에 든 프로세스를 함께 끝내는 Windows 작업 개체의 핸들.
    핸들을 일부러 닫지 않는다: 이 프로세스가 끝나 핸들이 닫히는 것이 신호다.

    안에 든 프로세스가 띄운 자식은 작업 개체에 넣지 않는다(SILENT_BREAKAWAY_OK). 전용 환경의 python.exe는 실제
    파이썬을 자기 작업 개체로 묶어 두므로 그쪽은 이어서 끝나고, 명령이 따로 띄운 전용 Chrome은 기본 파이썬으로
    바로 돌리던 때처럼 남는다(로그인 뒤 계속 떠 있어야 한다)."""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = Extended()
    limits.BasicLimitInformation.LimitFlags = 0x2000 | 0x1000  # KILL_ON_JOB_CLOSE | SILENT_BREAKAWAY_OK
    if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):  # 9: 확장 한도
        raise ctypes.WinError(ctypes.get_last_error())

    def add(process_handle: int) -> None:
        if not kernel32.AssignProcessToJobObject(job, int(process_handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    return add


def _run_bound(command: list[str], env: dict[str, str]) -> int:
    """command를 자식으로 돌리고 종료 코드를 돌려준다. 표준 입출력과 현재 폴더는 그대로 물려준다.
    자식은 멈춘 채로 만들어 작업 개체에 넣은 뒤에 풀어 준다. 그 사이에 이 프로세스가 죽어도 자식은 한 줄도 돌지 않는다."""
    if os.name != "nt":
        return subprocess.run(command, env=env).returncode
    import ctypes

    add = _job_that_ends_with_me()
    process = subprocess.Popen(command, env=env, creationflags=0x00000004)  # CREATE_SUSPENDED
    try:
        add(process._handle)
        if ctypes.WinDLL("ntdll").NtResumeProcess(ctypes.c_void_p(int(process._handle))) != 0:
            raise OSError("NtResumeProcess")
    except BaseException:
        process.kill()
        process.wait()
        raise
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:  # Ctrl+C는 자식도 받는다. 자식이 스스로 정리하고 끝낼 때까지 기다린다
            continue


def _refuse(exc: Exception) -> int:
    """시작하지 않은 까닭을 알린다. 표준 출력의 `ERROR 사유`는 신고 창·일괄 명령이 읽고, 표준 오류의 한 줄은
    실패하면 표준 오류의 마지막 줄만 보여 주는 프로그램(등기부등본 발급)이 읽는다."""
    print(f"ERROR {exc}", flush=True)
    print(str(exc), file=sys.stderr, flush=True)
    return ENV_EXIT


def run_in_env(module: str, argv: list[str]) -> int | None:
    """명령 진입점(`python -m 모듈`)의 맨 처음에 부른다. None이면 지금 파이썬이 전용 환경이니 그대로 진행한다.
    정수면 그것이 종료 코드다: 다른 파이썬으로 불렸으면 전용 환경으로 한 번 다시 실행한 결과이고, 전용 환경이
    없거나 맞지 않으면 한 줄 안내를 찍고 ENV_EXIT를 돌려준다(아무 화면도 열기 전이다)."""
    try:
        python = browser_python()
    except EnvError as exc:
        return _refuse(exc)
    if in_env() or os.environ.get(_GUARD_ENV):
        return None
    sys.stdout.flush()
    try:
        return _run_bound([python, "-u", "-m", module, *argv], dict(os.environ, **{_GUARD_ENV: "1"}))
    except OSError as exc:
        return _refuse(EnvError(f"전용 환경(.venv)으로 명령을 시작하지 못했습니다({type(exc).__name__}). "
                                f"시작하지 않았습니다. {HOW}"))


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:  # 다른 파이썬이 전용 환경을 점검할 때: 맞지 않는 것을 한 줄씩
        lines = problems()
        sys.stdout.reconfigure(encoding="utf-8")  # 읽는 쪽(_problems_of_env)과 약속한 인코딩
        print("\n".join(lines))
        sys.exit(1 if lines else 0)
    sys.exit(2)
