"""위택스 양도소득분 회계파일신고. 브라우저 조작은 Ego Lite runtime.mjs가 맡는다.

py -m wetax.conversion open
py -m wetax.conversion prepare <신고파일.Y13> [--resume-login]
py -m wetax.conversion run <신고파일.Y13> [--resume-login] [--auto-submit]
py -m wetax.conversion submit <신고파일.Y13> [--auto-submit]
py -m wetax.conversion release <신고파일.Y13>   # 「제출 여부 확인 필요」 풀기(위택스에서 미접수를 확인한 뒤에만)

prepare는 검증까지만 한다. run은 검증한 뒤 제출 목록에서 멈추고, 사용자가 Chrome에서 「제출」과 확인 창을 직접
누르기를 기다렸다가 결과 화면을 읽는다(2026-12-11 사용자 결정). --auto-submit을 주면 예전처럼 프로그램이 누른다.
최초 로그인은 사용자가 직접 한다.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import submit_guard
from submit_guard import certificate

from . import ego
from .filing import check_file


CANCEL_ENV = "YANGDOSEOKSA_CANCEL_FILE"  # hometax.checkpoint.CANCEL_ENV와 같아야 한다(시험으로 확인)
NEEDS_CHECK = "NEEDS_CHECK"
NEEDS_CHECK_PHRASES = ("제출 여부를 모릅니다", "잠금 파일이 남음")


def release(filing: Path, root: Path | None = None) -> str:
    """사용자가 위택스 신고내역에서 접수되지 않은 것을 확인한 뒤 고른 경우에만 부른다. 제출 단계에서 멈춘(submitting) 기록과
    중단된 실행이 남긴 잠금 파일을 푼다. 접수·결과 불명 기록은 풀지 않는다."""
    import hashlib
    state_file = (root or work_dir()) / "chrome-session.json"
    lock = Path(str(state_file) + ".lock")
    sha256 = hashlib.sha256(Path(filing).read_bytes()).hexdigest()
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    status = state.get("history", {}).get(sha256, {}).get("status")
    if status not in (None, "submitting"):
        raise RuntimeError("이 파일은 접수됐거나 결과가 불명확한 기록이 있어 풀지 않습니다. 위택스 신고내역을 확인하세요.")
    if status is None and not lock.exists():
        raise RuntimeError("이 파일은 「제출 여부 확인 필요」 상태가 아닙니다. 풀 것이 없습니다.")
    if status == "submitting":
        state["history"].pop(sha256)
        state["status"] = ""
        temporary = state_file.with_name(state_file.name + f".{uuid.uuid4().hex}.tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, state_file)
    lock.unlink(missing_ok=True)
    return "확인 필요를 풀었습니다. 다시 진행할 수 있습니다."


def _cert_name_hint() -> str:
    """금고 위택스 인증서 항목의 이름(cert_name, 비밀 아님). 인증서가 여럿일 때 고르는 데만 쓴다. 못 읽으면 ""."""
    try:
        from . import login as wetax_login

        return wetax_login.load().certificate_name or ""
    except Exception:
        return ""


def _owner(filing: Path) -> str:
    """신고 파일(.Y13 02 레코드)의 신고인 성명. 제출 단추를 누르기 직전 화면 목록의 성명과 견준다. 못 읽으면 ""."""
    try:
        from hometax.batch import taxpayer_name

        return taxpayer_name(filing)
    except (OSError, ValueError):
        return ""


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
        # 신고 창이 정한 취소 파일(일괄 신고가 하위 명령에 물려줌)이 있으면 그것을 쓴다. 정상 종료 길로 멈춰 되돌림이 돈다.
        "cancel_file": os.environ.get(CANCEL_ENV, "").strip() or str(base / f"cancel-{uuid.uuid4().hex}"),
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
        config.update(filing=str(source.path), sha256=source.sha256, owner=_owner(source.path))
    return config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("open", "prepare", "run", "submit", "release"))
    parser.add_argument("filing", type=Path, nargs="?")
    parser.add_argument("--resume-login", action="store_true")
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--space-id", type=int)
    parser.add_argument("--browser", choices=("ego", "chrome"))
    parser.add_argument("--auto-submit", action="store_true", help="프로그램이 제출 단추를 누른다(기본은 사용자가 직접)")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if args.action == "release":
        try:
            if args.filing is None:
                raise ValueError("신고 파일(.Y13)을 지정하세요.")
            print(release(args.filing, args.work_dir))
            print("RESULT {}")
            return 0
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"ERROR {exc}")
            return 1
    try:
        config = configuration(args.action, args.filing, resume_login=args.resume_login,
                               root=args.work_dir, space_id=args.space_id, browser=args.browser,
                               auto_submit=args.auto_submit)
        if args.action in ("run", "submit"):  # 첫 실제 제출 전 인증서 확인(2026-12-18). 검증만은 묻지 않는다
            print(certificate.confirm_before_submit("위택스", _cert_name_hint()), flush=True)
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
        if any(line.startswith("ERROR ") and any(p in line for p in NEEDS_CHECK_PHRASES) for line in output.splitlines()):
            print(f"{NEEDS_CHECK} 위택스", flush=True)  # 신고 창이 「확인 필요 풀기」를 묻는 표식
        if (result.returncode or not has_result) and not has_error:  # 사유가 이미 있으면 덮지 않는다
            print("ERROR 브라우저 작업을 마치지 못했습니다. 브라우저 연결과 조작권을 확인하세요.")
        return 1 if result.returncode or not has_result or any(line.startswith("ERROR ") for line in output.splitlines()) else 0
    except submit_guard.SubmitBlocked as exc:  # 인증서 확인 거절: 브라우저를 열지 않고 멈췄다
        print(f"SUBMIT_BLOCKED {exc}")
        print(f"ERROR {exc}")
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ERROR {exc}")
        return 1


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("wetax.conversion", sys.argv[1:])
    sys.exit(main() if code is None else code)
