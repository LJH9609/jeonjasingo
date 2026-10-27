"""홈택스·위택스 신고 파일 여러 개를 한 번에 신고하고 접수증·납부서를 받는다.

py -m hometax.batch <신고파일...> [--out 저장폴더] [--wait 분]
py -m hometax.batch --check <신고파일...>   # 검증만: 로그인·올리기·검증·미제출 목록까지, 제출하지 않음

순서(2026-10-23 사용자 지시): 위택스 Y13을 먼저 제출한다 → 위택스 납부서의 가상계좌가 찍히는 동안(부과처리
5~10분) 홈택스 .01을 신고하고 접수증·납부서를 받는다 → 위택스 납부서를 받는다. 지방소득세는 신고서 없이
납부서만 받는다.

각 단계는 이미 검증된 명령(`wetax.conversion run`, `hometax.conversion run`, `wetax.slip`)을 별도 프로세스로
돌린다. 한 파일이 실패해도 다른 파일은 계속하되, 제출 뒤 결과가 불명확한 파일은 재제출하지 않는다(각 명령의
제출 이력 보호). 저장 폴더를 주지 않으면 신고 파일과 같은 폴더에 둔다.
"""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

WARNING_PREFIX = "경고 확인 필요"  # hometax.conversion.WARNING_PREFIX와 같아야 한다(테스트로 확인)
FORMS = {"C1163": "양도소득세", "G1015": "증여세", "G1010": "상속세"}  # 01 레코드 서식코드 앞 5자리


@dataclass
class Item:
    path: str
    site: str  # "wetax" | "hometax"
    tax: str
    status: str = "pending"  # submitted | failed | unknown | saved | checked | warning
    message: str = ""
    files: dict = field(default_factory=dict)


def classify(path: Path) -> Item:
    if path.suffix.upper() == ".Y13":
        return Item(str(path), "wetax", "지방소득세")
    if path.suffix.lower() == ".01":
        form = path.read_bytes()[2:7].decode("ascii", "replace")
        if not form.strip():
            raise ValueError(f"{path.name}: 빈 파일이거나 서식코드가 없습니다.")
        if form in FORMS:
            return Item(str(path), "hometax", FORMS[form])
        raise ValueError(f"{path.name}: 서식코드 {form}는 지원하지 않는 홈택스 신고 파일입니다.")
    raise ValueError(f"{path.name}: 홈택스(.01)·위택스(.Y13) 신고 파일이 아닙니다.")


def plan(paths: list[Path]) -> list[Item]:
    """위택스를 먼저, 홈택스를 뒤에 둔다. 같은 사이트 안에서는 고른 순서를 지킨다."""
    items = [classify(path) for path in paths]
    return [item for item in items if item.site == "wetax"] + [item for item in items if item.site == "hometax"]


def _run(args: list[str]) -> tuple[int, dict | None, str]:
    """하위 명령을 돌려 출력을 들여써 보여 준다(하위 RESULT·ERROR가 이 명령의 결과로 읽히지 않게)."""
    command = [sys.executable, "-u", "-m", *args]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace", cwd=Path(__file__).resolve().parents[1])
    result, error = None, ""
    for line in process.stdout:
        line = line.rstrip("\n")
        if line.startswith("RESULT "):
            try:
                result = json.loads(line[7:])
            except ValueError:
                result = None
            continue
        if line.startswith("ERROR ") and not error:  # 첫 사유가 원인이다. 뒤의 일반 안내로 덮지 않는다
            error = line[6:]
        if line.strip() and not line.startswith(("Call log:", "  - ")):
            print("  " + line, flush=True)
    return process.wait(), result, error


def run(paths: list[Path], out_dir: Path | None = None, wait_minutes: float = 20) -> list[Item]:
    items = plan(paths)
    total = len(items)
    for index, item in enumerate(items, 1):
        path = Path(item.path)
        out = out_dir or path.parent
        print(f"STEP [{index}/{total}] {'위택스' if item.site == 'wetax' else '홈택스'} {item.tax} 신고: {path.name}",
              flush=True)
        if item.site == "wetax":
            code, result, error = _run(["wetax.conversion", "run", str(path), "--browser", "chrome"])
            status = (result or {}).get("status")
            if status == "submitted":
                item.status = "submitted"
            elif status == "submission_unknown":
                item.status, item.message = "unknown", "제출 결과를 확정하지 못했습니다. 위택스 신고내역을 확인하세요."
            else:
                item.status, item.message = "failed", error or "위택스 신고를 마치지 못했습니다."
        else:
            code, result, error = _run(["hometax.conversion", "run", item.tax, str(path), str(out)])
            if code == 0 and result and result.get("receipt_no"):
                item.status = "saved"
                item.files = {k: v for k, v in result.items() if k == "receipt" or k.startswith("payment")}
                item.message = result.get("payment_error", "")
            else:
                item.status, item.message = _failure(error, "홈택스 신고를 마치지 못했습니다.")
        print(f"STEP [{index}/{total}] {item.status} {item.message}".rstrip(), flush=True)
    for item in items:
        if item.site != "wetax" or item.status != "submitted":
            continue
        path = Path(item.path)
        print(f"STEP 위택스 납부서(가상계좌 대기 최대 {wait_minutes:g}분): {path.name}", flush=True)
        code, result, error = _run(["wetax.slip", str(path), str(out_dir or path.parent), "--wait", f"{wait_minutes:g}"])
        if code == 0 and result and result.get("status") == "saved":
            item.status, item.files = "saved", {"payment": result["payment"]}
        else:
            item.message = (error or "납부서를 받지 못했습니다.") + f" 나중에 py -m wetax.slip \"{path}\" 로 다시 받으세요."
    return items


def _failure(error: str, default: str) -> tuple[str, str]:
    """홈택스 경고 확인 창에서 멈춘 파일은 실패와 구별한다(사람이 경고를 보고 직접 제출할지 정한다)."""
    if error.startswith(WARNING_PREFIX):
        return "warning", error
    return "failed", error or default


def check_command(item: Item) -> list[str]:
    """검증만 할 때 부르는 명령. 두 사이트 모두 prepare(로그인·올리기·검증·미제출 목록)이며 제출하지 않는다."""
    if item.site == "wetax":
        return ["wetax.conversion", "prepare", item.path, "--browser", "chrome"]
    return ["hometax.conversion", "prepare", item.tax, item.path]


def check(paths: list[Path]) -> list[Item]:
    """`--check`: 신고 직전(검증 통과·미제출 한 건)까지만 확인한다. 제출·납부서 명령은 부르지 않는다."""
    items = plan(paths)
    total = len(items)
    for index, item in enumerate(items, 1):
        site = "위택스" if item.site == "wetax" else "홈택스"
        print(f"STEP [{index}/{total}] {site} {item.tax} 검증(제출 안 함): {Path(item.path).name}", flush=True)
        code, result, error = _run(check_command(item))
        rows = (result or {}).get("rows") or []
        if code == 0 and len(rows) == 1:
            item.status = "checked"
            row = rows[0]
            amount = row.get("payable")
            item.message = f"{row.get('name', '')} 납부세액 {amount:,}원" if isinstance(amount, int) else ""
            if row.get("note"):
                item.message += f" ({row['note']})"
        else:
            item.status, item.message = _failure(error, f"{site} 검증을 마치지 못했습니다.")
        print(f"STEP [{index}/{total}] {item.status} {item.message}".rstrip(), flush=True)
    return items


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    out_dir, wait, check_only = None, 20.0, False
    paths: list[Path] = []
    rest = list(argv)
    while rest:
        arg = rest.pop(0)
        if arg == "--out":
            out_dir = Path(rest.pop(0))
        elif arg == "--wait":
            wait = float(rest.pop(0))
        elif arg == "--check":
            check_only = True
        else:
            paths.append(Path(arg))
    if not paths:
        print(__doc__)
        return 2
    try:
        items = check(paths) if check_only else run(paths, out_dir, wait)
    except (OSError, ValueError) as exc:
        print(f"ERROR {exc}")
        return 1
    print("RESULT " + json.dumps({"items": [asdict(item) for item in items], "check": check_only},
                                 ensure_ascii=False))
    done = "checked" if check_only else "saved"
    return 0 if all(item.status == done for item in items) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
