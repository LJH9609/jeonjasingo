"""홈택스 명령의 실행 기록 파일.

신고 창의 기록칸은 창을 닫으면 사라져, 2026-10-27 로그인 직후 멈춘 실행의 멈춘 줄을 확인하지
못했다. 명령이 낸 줄을 시각과 함께 로컬 파일에도 남기고, 예외는 줄 번호가 보이는 전체 추적을 파일에만
쓴다. 아이디·비밀번호는 어떤 명령도 출력하지 않으므로 기록에도 남지 않는다. 기록에는 신고 화면의 성명·
금액이 들어가므로 로컬에만 둔다.
"""
from __future__ import annotations

import sys
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

from . import checkpoint, credentials

KEEP = 50  # 최근 기록 파일 수


def folder() -> Path:
    return checkpoint.root() / "logs"


class _Tee:
    """원래 출력은 그대로 두고, 같은 내용을 줄마다 시각을 붙여 파일에 쓴다."""

    def __init__(self, stream, file):
        self.stream, self.file, self.partial = stream, file, ""

    def write(self, text: str) -> int:
        safe_text = credentials.mask_text(text)
        self.stream.write(safe_text)
        lines = (self.partial + safe_text).split("\n")
        self.partial = lines.pop()
        for line in lines:
            self.file.write(f"{time.strftime('%H:%M:%S')} {line}\n")
        self.file.flush()
        return len(text)

    def flush(self) -> None:
        self.stream.flush()
        self.file.flush()

    def close_partial(self) -> None:
        if self.partial:
            self.write("\n")

    def __getattr__(self, name):
        return getattr(self.stream, name)


_active: list[_Tee] = []


def _prune(directory: Path) -> None:
    for old in sorted(directory.glob("*.log"))[:-KEEP]:
        try:
            old.unlink()
        except OSError:
            pass


@contextmanager
def recording(command: str):
    """이 블록 동안의 표준 출력을 기록 파일에도 쓴다. 파일을 못 만들면 기록 없이 진행한다."""
    directory = folder()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{time.strftime('%Y%m%d-%H%M%S')}-{command}.log"
        file = path.open("a", encoding="utf-8")
    except OSError:
        yield None
        return
    tee = _Tee(sys.stdout, file)
    sys.stdout = tee
    _active.append(tee)
    try:
        file.write(f"{time.strftime('%H:%M:%S')} 명령: {command}\n")
        yield path
    finally:
        tee.close_partial()
        _active.remove(tee)
        sys.stdout = tee.stream
        file.close()
        _prune(directory)


def exception() -> None:
    """처리 중인 예외의 전체 추적을 비밀 마스킹 후 화면이 아닌 기록 파일에만 쓴다."""
    if _active:
        tee = _active[-1]
        tee.file.write(credentials.mask_text(traceback.format_exc()))
        tee.file.flush()
