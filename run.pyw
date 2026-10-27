"""더블클릭 실행. 전용 가상환경의 pythonw로 main.py를 연다."""

import ctypes
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parent
python = root / ".venv" / "Scripts" / "pythonw.exe"
try:
    if not python.exists():
        raise FileNotFoundError("전용 Python 환경이 없습니다. setup.ps1을 먼저 실행하세요.")
    subprocess.Popen([str(python), str(root / "main.py"), *sys.argv[1:]], cwd=root)
except OSError as exc:
    ctypes.windll.user32.MessageBoxW(0, str(exc), "전자신고 실행 오류", 0x10)
