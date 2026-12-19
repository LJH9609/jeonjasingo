"""홈택스 명령의 실행 기록 파일.

신고 창의 기록칸은 창을 닫으면 사라져, 2026-10-27 로그인 직후 멈춘 실행의 멈춘 줄을 확인하지
못했다. 명령이 낸 줄을 시각과 함께 로컬 파일에도 남기고, 예외는 줄 번호가 보이는 전체 추적을 파일에만
쓴다. 아이디·비밀번호는 어떤 명령도 출력하지 않으므로 기록에도 남지 않는다. 기록에는 신고 화면의 성명·
금액이 들어가므로 로컬에만 둔다.
"""
from __future__ import annotations

import re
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


TEXT_LIMIT = 300  # 실행 기록에 남기는 화면 글자 수
_NUMBERS = re.compile(r"\d[\d\-*.,/ ]{2,}\d|\d{3,}")  # 주민·사업자·전화·계좌번호와 금액(세 자리 이상 숫자)
# 로그인 상태 머리글의 「성명 회원정보조회」와 본문의 「성명 님」·「성명님께」(2026-12-19 기록에 성명이 남았다)
_NAME = re.compile(r"[가-힣A-Za-z]{2,20}(\s*(?:님|회원정보조회))")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def mask_screen_text(text: str) -> str:
    """화면 글자를 기록용으로 가린다. 비밀값(credentials.mask_text)에 더해 세 자리 이상 숫자 묶음·전자우편·「님」·「회원정보조회」 앞 성명을 지운다."""
    masked = credentials.mask_text(" ".join(str(text or "").split()))
    masked = _EMAIL.sub("[전자우편]", masked)
    masked = _NAME.sub(r"[이름]\1", masked)
    return _NUMBERS.sub("[번호]", masked)


def snapshot(page, label: str) -> Path | None:
    """멈춘 화면의 스크린샷과 가린 글자 일부를 실행 기록 폴더에 남긴다. 실패하면 조용히 넘어간다.

    기록 중이면 기록 파일에 한 줄을 쓰고, 아니면(login()을 직접 부른 경우) 같은 내용을 옆 .txt에 쓴다.
    파일은 로컬 기록 폴더에만 두고 최근 KEEP개만 남긴다. 입력칸 값은 글자로 읽지 않는다(innerText)."""
    directory = folder()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    shot: Path | None = directory / f"{stamp}-{label}.png"
    try:
        page.screenshot(path=str(shot), timeout=5000)
    except Exception as exc:
        print(f"STEP 기록: 화면 저장 실패({type(exc).__name__})", flush=True)
        shot = None
    try:
        text = page.locator("body").inner_text(timeout=3000)
    except Exception as exc:
        text = f"(화면 글자를 읽지 못함: {type(exc).__name__})"
    try:
        url = str(page.url).split("?")[0]
    except Exception:
        url = ""
    line = f"멈춘 화면 {shot.name if shot else '없음'} · 주소 {url} · 글자 「{mask_screen_text(text)[:TEXT_LIMIT]}」"
    if _active:
        print(f"STEP 기록: {line}", flush=True)
    else:
        note = directory / f"{stamp}-{label}.txt"
        try:
            note.write_text(f"{time.strftime('%H:%M:%S')} {line}\n", encoding="utf-8")
            print(f"STEP 기록: 멈춘 화면을 {directory}에 남겼습니다({note.name})", flush=True)
        except OSError:
            pass
    for pattern in ("*.png", "*.txt"):
        for old in sorted(directory.glob(pattern))[:-KEEP]:
            try:
                old.unlink()
            except OSError:
                pass
    return shot
