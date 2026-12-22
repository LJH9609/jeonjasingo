"""`py -m …`처럼 다른 파이썬으로 부른 명령을 실제 프로세스로 본다(가짜 명령, 사이트 접속 없음).

등기부등본 발급 프로그램이 부르는 방식 그대로다: 제한 시간이 있는 subprocess.run, 표준 입력은 넘기거나 막고,
출력은 붙잡는다. 부모(기본 파이썬)가 제한 시간으로 강제 종료되면 전용 환경 쪽 작업도 함께 끝나야 하고,
정상 종료 뒤 따로 띄운 프로세스(로그인 뒤 계속 떠 있어야 하는 Chrome 대역)는 남아야 한다.
"""
import locale
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import runtime_env

ROOT = Path(__file__).resolve().parents[1]
BASE_PYTHON = getattr(sys, "_base_executable", "") or ""
pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not runtime_env.in_env() or not BASE_PYTHON
    or os.path.normcase(BASE_PYTHON) == os.path.normcase(sys.executable),
    reason="Windows에서 이 저장소의 .venv로 돌 때만: 부모로 쓸 기본 파이썬과 전용 환경이 둘 다 있어야 한다")

FAKE = r'''
"""가짜 명령: 진입점은 진짜 명령과 같은 모양이다."""
import subprocess
import sys
import time
from pathlib import Path


def tick(path, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(".")
        time.sleep(0.1)


def main(argv):
    folder = Path(argv[1])
    if argv[0] == "beat":  # 따로 띄운 프로세스(Chrome 대역)
        tick(folder / "detached.txt", 6)
        return 0
    (folder / "prefix.txt").write_text(sys.prefix, encoding="utf-8")
    # hometax/browser.py가 전용 Chrome을 띄우는 방식과 같다
    subprocess.Popen([sys.executable, "-m", "fakecmd", "beat", str(folder)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    if argv[0] == "work":  # 오래 도는 작업(멈춘 로그인 대역)
        print("STEP 시작", flush=True)
        tick(folder / "work.txt", 8)
        return 0
    print("입력: " + sys.stdin.read().strip())
    print("한글 결과: 로그인했습니다.", flush=True)
    return 7


if __name__ == "__main__":
    import runtime_env

    code = runtime_env.run_in_env("fakecmd", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
'''


def size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def grows(path: Path, seconds: float = 1.2) -> bool:
    before = size(path)
    time.sleep(seconds)
    return size(path) > before


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """가짜 명령이 든 폴더. 부모는 기본 파이썬이고 runtime_env는 이 저장소의 것(전용 환경은 진짜 .venv)이다."""
    (tmp_path / "fakecmd.py").write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.delenv(runtime_env._GUARD_ENV, raising=False)
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")  # 등기부 프로그램이 넘기는 값
    yield tmp_path
    for _ in range(80):  # 따로 띄운 대역(6초)이 끝나야 임시 폴더를 지울 수 있다
        if not grows(tmp_path / "detached.txt", 0.3) and not grows(tmp_path / "work.txt", 0.3):
            break


def test_timeout_on_the_caller_also_ends_the_work_in_the_environment_but_not_what_it_detached(fake):
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        subprocess.run([BASE_PYTHON, "-m", "fakecmd", "work", str(fake)], cwd=fake, stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=4, creationflags=subprocess.CREATE_NO_WINDOW)
    assert time.monotonic() - started < 6  # 8초짜리 작업을 끝까지 기다리지 않는다
    assert os.path.samefile((fake / "prefix.txt").read_text(encoding="utf-8"), runtime_env.ENV_DIR)
    assert size(fake / "work.txt") > 0
    time.sleep(0.5)
    assert not grows(fake / "work.txt"), "부모가 강제 종료됐는데 전용 환경 쪽 작업이 계속 돈다"
    assert grows(fake / "detached.txt"), "따로 띄운 프로세스(Chrome 대역)는 함께 끝나면 안 된다"


def test_normal_end_keeps_exit_code_korean_output_stdin_and_the_detached_process(fake):
    done = subprocess.run([BASE_PYTHON, "-m", "fakecmd", "echo", str(fake)], cwd=fake, input="가상 입력".encode(),
                          capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    out = done.stdout.decode("utf-8")
    assert done.returncode == 7
    assert "입력: 가상 입력" in out and "한글 결과: 로그인했습니다." in out
    assert grows(fake / "detached.txt"), "명령이 정상으로 끝난 뒤 따로 띄운 프로세스가 남아 있어야 한다"


@pytest.fixture
def wrong(tmp_path, monkeypatch):
    """요구 목록과 맞지 않는 전용 환경을 가진 가짜 프로그램 폴더(진짜 venv, 패키지 없음)."""
    shutil.copy(ROOT / "runtime_env.py", tmp_path / "runtime_env.py")
    (tmp_path / "requirements-browser.txt").write_text("# 가상 목록\n가상-없는-패키지==1.0\n", encoding="utf-8")
    (tmp_path / "fakecmd.py").write_text(FAKE, encoding="utf-8")
    subprocess.run([BASE_PYTHON, "-m", "venv", "--without-pip", str(tmp_path / ".venv")], check=True, timeout=120)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv(runtime_env._GUARD_ENV, raising=False)
    return tmp_path


@pytest.mark.parametrize("encoding", ["utf-8", ""])
def test_wrong_environment_gives_one_korean_line_on_stderr_and_a_fixed_exit_code(wrong, monkeypatch, encoding):
    """등기부 프로그램은 실패하면 표준 오류의 마지막 줄만 사용자에게 보인다. 파이썬 오류가 아니라 안내여야 한다."""
    if encoding:
        monkeypatch.setenv("PYTHONIOENCODING", encoding)
    else:
        monkeypatch.delenv("PYTHONIOENCODING", raising=False)
        monkeypatch.delenv("PYTHONUTF8", raising=False)
    done = subprocess.run([BASE_PYTHON, "-m", "fakecmd", "work", str(wrong)], cwd=wrong, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    used = encoding or locale.getpreferredencoding(False)
    err = [line.strip() for line in done.stderr.decode(used, "replace").splitlines() if line.strip()]
    assert done.returncode == runtime_env.ENV_EXIT
    assert len(err) == 1, err
    assert "가상-없는-패키지 없음(필요 1.0)" in err[0] and "setup.ps1" in err[0] and "Traceback" not in err[0]
    assert "credentials" not in err[0].lower() and "FileNotFoundError" not in err[0]  # 등기부 쪽이 다른 안내를 덧붙이는 낱말
    assert "ERROR " in done.stdout.decode(used, "replace")
    assert not (wrong / "prefix.txt").exists()  # 아무것도 시작하지 않았다
