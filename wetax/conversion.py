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


STATE_FILES = {"chrome": "chrome-session.json", "ego": "session.json"}


def release(filing: Path, root: Path | None = None) -> str:
    """사용자가 위택스 신고내역에서 접수되지 않은 것을 확인한 뒤 고른 경우에만 부른다. 제출 단계에서 멈춘(submitting) 기록과
    중단된 실행이 남긴 잠금 파일을 Chrome·Ego Lite 양쪽에서 푼다. 접수·결과 불명 기록이 한쪽이라도 있으면 풀지 않는다.
    잠금을 남긴 것이 다른 신고 파일이면 그 신고를 「확인 필요」로 적은 뒤 푼다(그 신고가 제출됐을 수 있다)."""
    import hashlib
    sha256 = hashlib.sha256(Path(filing).read_bytes()).hexdigest()
    files = [(root or work_dir()) / name for name in STATE_FILES.values()]
    states = {file: json.loads(file.read_text(encoding="utf-8")) for file in files if file.exists()}
    status = {file: state.get("history", {}).get(sha256, {}).get("status") for file, state in states.items()}
    if any(value not in (None, "submitting") for value in status.values()):
        raise RuntimeError("이 파일은 접수됐거나 결과가 불명확한 기록이 있어 풀지 않습니다. 위택스 신고내역을 확인하세요.")
    stuck = [file for file, value in status.items() if value == "submitting"]
    # 멈춘 기록이 있으면 그쪽 잠금만 푼다. 다른 브라우저의 잠금은 지금 도는 작업의 것일 수 있다.
    locks = [lock for lock in (Path(f"{file}.lock") for file in stuck or files) if lock.exists()]
    if not stuck and not locks:
        raise RuntimeError("이 파일은 「제출 여부 확인 필요」 상태가 아닙니다. 풀 것이 없습니다.")
    changed = {file: states[file] for file in stuck}
    for state in changed.values():
        state["history"].pop(sha256)
        state["status"] = ""
    others = []
    for lock in locks:
        try:
            left = json.loads(lock.read_text(encoding="utf-8"))
            owner, name = left["sha256"], left["filing"]
        except (ValueError, TypeError, KeyError):
            continue  # 누구의 것인지 적히지 않은 잠금(로그인 창, 옛 판)
        file = lock.with_suffix("")
        state = states.setdefault(file, {})
        if owner != sha256 and owner not in state.setdefault("history", {}):
            state["history"][owner] = {"status": "submitting"}
            changed[file] = state
            others.append(name)
    for file, state in changed.items():
        temporary = file.with_name(file.name + f".{uuid.uuid4().hex}.tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, file)
    for lock in locks:
        lock.unlink(missing_ok=True)
    note = f" 중간에 끊긴 다른 신고({', '.join(others)})는 「확인 필요」로 남겼습니다." if others else ""
    return "확인 필요를 풀었습니다. 다시 진행할 수 있습니다." + note


def cut_off(config: dict, output: str) -> str:
    """브라우저 작업이 까닭도 결과도 남기지 못하고 끊겼으면(강제 종료) 그 안내, 아니면 "". 그 사이 사용자가 냈을 수 있다."""
    if any(line.startswith(("ERROR ", "RESULT ")) for line in output.splitlines()):
        return ""
    if not Path(config["state_file"] + ".lock").exists():
        return ""
    return ("브라우저 작업이 중간에 끊겼습니다(잠금 파일이 남음). 제출 여부를 모릅니다. 위택스 신고내역에서 접수됐는지 확인하세요. "
            "자동 재제출하지 않습니다.")


def _cert_name_hint() -> str:
    """금고 위택스 인증서 항목의 이름(cert_name, 비밀 아님). 인증서가 여럿일 때 고르는 데만 쓴다. 못 읽으면 ""."""
    try:
        from . import login as wetax_login

        return wetax_login.load().certificate_name or ""
    except Exception:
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
        "state_file": str(base / STATE_FILES[browser]),
        "other_state_file": str(base / STATE_FILES["ego" if browser == "chrome" else "chrome"]),  # 이력만 읽는다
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
        # owner·payable·year는 runtime.mjs가 위택스 신고 목록과 견준다
        config.update(filing=str(source.path), sha256=source.sha256, owner=source.owner, payable=source.payable,
                      year=source.year)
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
        why = cut_off(config, "".join(lines))
        if why:
            lines.append(f"ERROR {why}\n")
            print(lines[-1], end="", flush=True)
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
