"""위택스 양도소득분 회계파일신고. 브라우저 조작은 Ego Lite runtime.mjs가 맡는다.

py -m wetax.conversion open
py -m wetax.conversion prepare <신고파일.Y13> [--resume-login]
py -m wetax.conversion run <신고파일.Y13> [--resume-login] [--auto-submit]
py -m wetax.conversion submit <신고파일.Y13> [--auto-submit]

prepare는 검증까지만 한다. run은 검증한 뒤 제출 목록에서 멈추고, 사용자가 Chrome에서 「제출」과 확인 창을 직접
누르기를 기다렸다가 결과 화면을 읽는다(2026-12-11 사용자 결정). --auto-submit을 주면 예전처럼 프로그램이 누른다.
최초 로그인은 사용자가 직접 한다.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import uuid
from pathlib import Path

from . import ego
from .filing import check_file


def work_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "yangdoseoksa" / "wetax"


def configuration(action: str, filing: Path | None = None, *, resume_login: bool = False,
                  root: Path | None = None, space_id: int | None = None,
                  browser: str | None = None, python_executable: str | None = None,
                  auto_submit: bool = False) -> dict:
    if action not in ("open", "prepare", "run", "submit"):
        raise ValueError("지원하지 않는 위택스 작업입니다.")
    base = root or work_dir()
    browser = browser or ("ego" if action == "prepare" else "chrome")
    if browser not in ("ego", "chrome"):
        raise ValueError("지원하지 않는 브라우저입니다.")
    if browser == "ego" and action in ("run", "submit"):
        raise ValueError("Ego Lite는 검증 전용입니다. 실제 제출은 Chrome을 사용하세요.")
    config = {
        "action": action, "browser": browser,
        "state_file": str(base / ("chrome-session.json" if browser == "chrome" else "session.json")),
        "cancel_file": str(base / f"cancel-{uuid.uuid4().hex}"),
        "space_name": "yangdoseoksa-wetax", "resume_login": resume_login, "auto_submit": auto_submit,
        "python_executable": python_executable or sys.executable,
        "repo_root": str(Path(__file__).resolve().parents[1]),
    }
    if space_id is not None:
        config["space_id"] = space_id
    if action != "open":
        if filing is None:
            raise ValueError("신고 파일(.Y13)을 선택하세요.")
        source = check_file(filing)
        config.update(filing=str(source.path), sha256=source.sha256)
    return config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("open", "prepare", "run", "submit"))
    parser.add_argument("filing", type=Path, nargs="?")
    parser.add_argument("--resume-login", action="store_true")
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--space-id", type=int)
    parser.add_argument("--browser", choices=("ego", "chrome"))
    parser.add_argument("--auto-submit", action="store_true", help="프로그램이 제출 단추를 누른다(기본은 사용자가 직접)")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        config = configuration(args.action, args.filing, resume_login=args.resume_login,
                               root=args.work_dir, space_id=args.space_id, browser=args.browser,
                               auto_submit=args.auto_submit)
        command = ego.command(config, Path(config["state_file"]).parent / "rounds")
        # Ego Lite의 console 출력은 stderr로 온다(2026-10-23 실측). QProcess도 두 채널을 합친다.
        # 줄마다 바로 내보낸다: 「제출 대기」 안내가 사용자가 제출을 누르기 전에 화면에 보여야 한다(2026-12-11).
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   encoding="utf-8", errors="replace")
        lines = []
        for line in process.stdout:
            lines.append(line)
            print(line, end="", flush=True)
        result = subprocess.CompletedProcess(command, process.wait())
        output = "".join(lines)
        has_result = any(line.startswith("RESULT ") for line in output.splitlines())
        if "Control of this task space is with the user" in output:
            print("ERROR Ego Lite 조작권이 사용자에게 있습니다. 사용자 작업을 마친 뒤 명시적으로 이어가세요.")
            return 1
        has_error = any(line.startswith("ERROR ") for line in output.splitlines())
        if (result.returncode or not has_result) and not has_error:  # 사유가 이미 있으면 덮지 않는다
            print("ERROR 브라우저 작업을 마치지 못했습니다. 브라우저 연결과 조작권을 확인하세요.")
        return 1 if result.returncode or not has_result or any(line.startswith("ERROR ") for line in output.splitlines()) else 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ERROR {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
