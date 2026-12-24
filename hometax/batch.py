"""홈택스·위택스 신고 파일 여러 개를 한 번에 신고하고 접수증·납부서를 받는다.

py -m hometax.batch <신고파일...> [--attach <신고파일.01> <첨부서류.pdf>]... [--out 저장폴더] [--wait 분] [--auto-submit]
py -m hometax.batch --check <신고파일...> [--attach ...]   # 검증만: 로그인·올리기·검증·미제출 목록까지, 제출하지 않음

첨부서류 PDF는 --attach로 낼 신고 파일과 짝지어 준다. 일괄 신고 창은 같은 칸의 신고 파일과 짝짓는다(2026-10-31
사용자 지시: 파일 이름의 성명으로 짝짓지 않는다). 그 신고가 접수된 뒤 `hometax.attach`로 제출한다. 짝인 신고 파일이
이번 일괄 신고의 양도소득세·증여세 신고가 아니거나, 이름에 「첨부서류」가 없거나(나누기 전 스캔), 이름에 다른 사람의
성명이 보이면 아무것도 제출하기 전에 멈춘다. 스캔은 일괄 신고 창이 `hometax.split`으로 나누는 안을 보여 주고
승인받아 나눈 뒤 첨부서류만 이 명령에 넘긴다.

제출 단추(2026-12-11 사용자 결정): 위택스·홈택스 모두 검증한 뒤 제출 목록에서 멈추고, 사용자가 Chrome에서 「제출」을
직접 누르기를 기다린다. 접수되면 접수증·납부서 받기와 이름 바꾸기는 다시 자동이다. --auto-submit을 주면 예전처럼
프로그램이 누른다.

순서(2026-10-23 사용자 지시): 위택스 Y13을 먼저 제출한다 → 위택스 납부서의 가상계좌가 찍히는 동안(부과처리
5~10분) 홈택스 .01을 신고하고 접수증·납부서를 받는다 → 위택스 납부서를 받는다. 지방소득세는 신고서 없이
납부서만 받는다.

각 단계는 이미 검증된 명령(`wetax.conversion run`, `hometax.conversion run`, `wetax.slip`)을 별도 프로세스로
돌린다. 한 파일이 실패해도 다른 파일은 계속하되, 제출 뒤 결과가 불명확한 파일은 재제출하지 않는다(각 명령의
제출 이력 보호). 저장 폴더를 주지 않으면 신고 파일과 같은 폴더에 둔다.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import checkpoint

WARNING_PREFIX = "경고 확인 필요"  # hometax.conversion.WARNING_PREFIX와 같아야 한다(테스트로 확인)
FORMS = {"C1163": "양도소득세", "G1015": "증여세", "G1010": "상속세"}  # 01 레코드 서식코드 앞 5자리
SCAN = "스캔(나눠서 첨부)"
ATTACH_TAXES = ("양도소득세", "증여세")  # 첨부서류를 자동으로 내는 세목(hometax.attach). 상속세는 미실측
# 신고인 성명 위치: (확장자, 01 레코드 서식코드) → (레코드 구분, 바이트 범위). 증여세 .01의 01 레코드 성명은 세무대리인이라
# 02 레코드의 수증자 성명을 쓴다(양도석사 gift_filing L02, 2026-10-30 실제 파일 대조). 위택스 .Y13도 02 레코드의
# 주민등록번호 뒤 30바이트다(2026-10-31 실제 파일 대조).
NAME_AT = {(".01", b"C116300"): (b"01", 71, 101), (".01", b"G101500"): (b"02", 22, 52),
           (".y13", b"C116300"): (b"02", 22, 52)}
SCAN_FIRST = ("{name}: 신고서·첨부서류를 함께 찍은 스캔은 먼저 나눠야 합니다. 일괄 신고 창의 칸에 넣으면 나누는 안을 "
              "보여 주고 나눕니다(명령: py -m hometax.split <스캔.pdf> <신고파일.01>). 이미 나눈 첨부서류라면 이름에 "
              "「첨부서류」를 넣으세요(예: 홍길동님_첨부서류.pdf).")


@dataclass
class Item:
    path: str
    site: str  # "wetax" | "hometax" | "attach"(첨부서류 PDF) | "scan"(나누기 전 스캔 PDF)
    tax: str
    status: str = "pending"  # submitted | failed | unknown | saved | checked | warning | incomplete
    message: str = ""
    files: dict = field(default_factory=dict)
    attachments: list = field(default_factory=list)  # 접수 뒤 제출할 첨부서류 PDF 경로


def classify_pdf(path: Path) -> Item:
    """이름에 「첨부서류」가 있으면 첨부서류, 접수증·납부서·나눈 신고서는 받지 않고, 나머지는 나눌 스캔이다.
    접수증·납부서도 이름에 신고인 성명이 있어 첨부서류로 짝지어질 수 있었다(2026-10-30 확인)."""
    stem = path.stem
    if "첨부서류" in stem:
        return Item(str(path), "attach", "첨부서류")
    if "접수증" in stem or "납부서" in stem:
        raise ValueError(f"{path.name}: 홈택스·위택스에서 받은 접수증·납부서는 첨부서류로 내지 않습니다.")
    if re.search(r"님_신고서(?: \(\d+\))?$", stem):
        raise ValueError(f"{path.name}: 나눈 신고서 PDF는 홈택스에 내지 않습니다(신고는 .01 파일로 합니다).")
    return Item(str(path), "scan", SCAN)


# 기한후신고(신고구분 상세코드 03)가 「해당여부 ×」로 적힌 국세청 파일설명서의 자리(상세코드 표). 쪽 번호는 보는 프로그램마다 달라 절 이름을 쓴다.
# 2026-12-24 홈택스 자료실에서 받은 원본(SHA-256 앞자리 157a0265, 75846d5a)에서 확인했다.
NO_LATE_FILING = {"상속세": "상속세 전자신고 파일설명서(2026년 2월) 「6. 파일명 부여 방법」",
                  "증여세": "증여세 전자신고 파일설명서(2025년 10월 v2.0) 「6. 파일명 부여 방법」"}


def late_filing_reason(path: Path) -> str:
    """기한후신고 파일을 받지 않는 까닭. 기한후신고 파일이 아니면 빈 문자열.

    이름 끝 두 자리(.03)나 01 레코드의 신고구분상세코드(양도소득세 36~37, 증여세·상속세 27~28바이트)가 03이면 기한후신고다. 이름만
    .01로 바꾼 파일도 받지 않는다. 양도소득세 파일설명서 V5.17(26쪽)은 03을 받지만 홈택스에서 어느 메뉴로 올리는지 화면 기록이
    없고, conversion은 예정·확정신고만 고른다. 상속세·증여세는 NO_LATE_FILING."""
    named = path.suffix.lower() == ".03"
    if not named and path.suffix.lower() != ".01":
        return ""
    raw = path.read_bytes()
    tax = FORMS.get(raw[2:7].decode("ascii", "replace"))
    if tax is None:
        return ""
    at = slice(35, 37) if tax == "양도소득세" else slice(26, 28)
    if not named and not any(line[:2] == b"01" and line[at] == b"03" for line in raw.splitlines()):
        return ""
    if tax == "양도소득세":
        why = ("이 프로그램은 예정신고·확정신고 메뉴로만 올릴 수 있어, 기한후신고 파일은 틀린 메뉴로 들어갈 수 있습니다. "
               "홈택스에서 기한후신고 메뉴를 직접 골라 신고하세요.")
    else:
        why = (f"국세청 {NO_LATE_FILING[tax]}의 신고구분 상세코드 표에 기한후신고는 해당 없음(×)으로 적혀 있습니다. "
               "홈택스에서 직접 작성하거나 서면으로 신고하세요.")
    what = "파일(.03)이라" if named else "파일(이름은 .01이지만 내용의 신고구분 상세코드가 03)이라"
    return f"{path.name}: {tax} 기한후신고 {what} 올리지 않았습니다. {why} 이름을 .01로 바꿔 올리지 마세요."


def classify(path: Path) -> Item:
    if path.suffix.lower() == ".pdf":
        return classify_pdf(path)
    if path.suffix.upper() == ".Y13":
        return Item(str(path), "wetax", "지방소득세")
    if path.suffix.lower() == ".01":
        form = path.read_bytes()[2:7].decode("ascii", "replace")
        if not form.strip():
            raise ValueError(f"{path.name}: 빈 파일이거나 서식코드가 없습니다.")
        if form in FORMS:
            if late := late_filing_reason(path):
                raise ValueError(late)
            return Item(str(path), "hometax", FORMS[form])
        raise ValueError(f"{path.name}: 서식코드 {form}는 지원하지 않는 홈택스 신고 파일입니다.")
    raise ValueError(late_filing_reason(path) or f"{path.name}: 홈택스(.01)·위택스(.Y13) 신고 파일이 아닙니다.")


def taxpayer_name(filing: Path) -> str:
    """신고인 성명(CP949). 양도소득세·증여세 .01과 지방소득세 .Y13만 안다. 일괄 신고 창이 칸의 신고인을 정하고,
    첨부서류 이름에 다른 사람의 성명이 있는지 볼 때 쓴다."""
    records = {line[:2]: line for line in reversed(filing.read_bytes().splitlines())}
    where = NAME_AT.get((filing.suffix.lower(), records.get(b"01", b"")[2:9]))
    if where is None:
        raise ValueError(f"{filing.name}: 신고인 성명은 양도소득세·증여세 신고 파일(.01)과 "
                         "지방소득세 신고 파일(.Y13)에서만 읽습니다.")
    kind, start, end = where
    name = records.get(kind, b"")[start:end].decode("cp949", "replace").strip()
    if not name:
        raise ValueError(f"{filing.name}: {kind.decode()} 레코드에서 성명을 읽지 못했습니다.")
    return name


def named_other(pdf: Path, owner: str, others=()) -> str:
    """PDF 이름에 보이는 다른 사람의 성명. 이름 앞의 「○○○님」이 신고인이 아니거나, 신고인 대신 다른 신고인(others)의
    성명이 들어 있으면 그 성명을 준다. 칸(짝)을 잘못 고른 첨부서류를 제출 전에 잡는다. 성명이 안 보이면 빈 문자열."""
    stem = pdf.stem
    lead = re.match(r"\s*([가-힣]{2,5})님", stem)
    if lead:
        return "" if lead.group(1) == owner else lead.group(1)
    if owner and owner in stem:
        return ""
    return next((name for name in others if name and name != owner and name in stem), "")


def plan(paths: list[Path], pairs=()) -> list[Item]:
    """위택스를 먼저, 홈택스를 뒤에 둔다. 같은 사이트 안에서는 고른 순서를 지킨다. pairs((신고 파일, 첨부서류))의
    첨부서류는 그 신고에 붙인다. 짝 없이 준 PDF는 받지 않는다."""
    items = [classify(path) for path in paths]
    for item in items:
        name = Path(item.path).name
        if item.site == "scan":  # 나누는 안은 사람이 승인해야 하므로 이 명령은 스캔을 나누지 않는다
            raise ValueError(SCAN_FIRST.format(name=name))
        if item.site == "attach":
            raise ValueError(f"{name}: 첨부서류는 낼 신고 파일과 짝지어 줍니다(--attach <신고파일.01> <첨부서류.pdf>). "
                             "일괄 신고 창에서는 그 신고 파일과 같은 칸에 넣으세요.")
    pair(list(pairs), [item for item in items if item.site == "hometax"])
    return [item for item in items if item.site == "wetax"] + [item for item in items if item.site == "hometax"]


def pair(pairs: list[tuple[Path, Path]], filings: list[Item]) -> None:
    """짝마다 첨부서류를 그 신고 파일에 붙인다. 신고 파일은 이번 일괄 신고의 양도소득세·증여세 신고여야 하고, 첨부서류는
    이름에 「첨부서류」가 있어야 하며(나누기 전 스캔·접수증·납부서가 아님), 이름에 다른 사람의 성명이 보이면 멈춘다."""
    if not pairs:
        return
    from . import attach  # 브라우저 모듈을 끌어오므로 첨부가 있을 때만 읽는다(화면용 .venv에는 Playwright가 없다)

    def owner(item: Item) -> str:
        try:
            return taxpayer_name(Path(item.path))
        except ValueError:
            return ""

    owners = {item.path: owner(item) for item in filings if item.tax in ATTACH_TAXES}
    by_path = {Path(item.path).resolve(): item for item in filings}
    used = set()
    for filing, pdf in pairs:
        item = by_path.get(filing.resolve())
        if item is None:
            raise ValueError(f"{pdf.name}: 짝인 신고 파일 {filing.name}이 이번 일괄 신고에 없습니다.")
        if item.tax not in ATTACH_TAXES:
            raise ValueError(f"{pdf.name}: {item.tax} 신고에는 첨부서류를 자동으로 내지 않습니다.")
        if classify(pdf).site == "scan":
            raise ValueError(SCAN_FIRST.format(name=pdf.name))
        if pdf.resolve() in used:
            raise ValueError(f"{pdf.name}: 같은 첨부서류를 두 신고에 짝지었습니다.")
        used.add(pdf.resolve())
        name = owners[item.path] or taxpayer_name(Path(item.path))  # 못 읽으면 사유를 내고 멈춘다
        other = named_other(pdf, name, [person for path, person in owners.items() if path != item.path])
        if other:
            raise ValueError(f"{pdf.name}: 파일 이름의 성명({other})이 짝인 신고 파일의 신고인({name})과 다릅니다. "
                             "그 사람의 신고 파일과 짝지으세요.")
        item.attachments.append(str(pdf))
    for item in filings:
        if item.attachments:
            attach.check_files([Path(p) for p in item.attachments])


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


def run(paths: list[Path], out_dir: Path | None = None, wait_minutes: float = 20, pairs=(),
        auto_submit: bool = False) -> list[Item]:
    items = plan(paths, pairs)
    submit = ["--auto-submit"] if auto_submit else []  # 기본은 사용자가 제출 단추를 직접 누른다
    total = len(items)
    for index, item in enumerate(items, 1):
        if checkpoint.cancel_requested():  # 취소했으면 다음 건을 시작하지 않는다
            print("STEP 취소: 남은 신고는 진행하지 않았습니다.", flush=True)
            break
        path = Path(item.path)
        out = out_dir or path.parent
        print(f"STEP [{index}/{total}] {'위택스' if item.site == 'wetax' else '홈택스'} {item.tax} 신고: {path.name}",
              flush=True)
        if item.site == "wetax":
            code, result, error = _run(["wetax.conversion", "run", str(path), "--browser", "chrome", *submit])
            status = (result or {}).get("status")
            if status == "submitted":
                item.status = "submitted"
            elif status == "submission_unknown":
                item.status, item.message = "unknown", "제출 결과를 확정하지 못했습니다. 위택스 신고내역을 확인하세요."
            else:
                item.status, item.message = _failure(error, "위택스 신고를 마치지 못했습니다.")
        else:
            code, result, error = _run(["hometax.conversion", "run", item.tax, str(path), str(out), *submit])
            if code == 0 and result and result.get("receipt_no"):
                item.status = "saved"
                item.files = {k: v for k, v in result.items()
                              if k == "receipt" or k.startswith("payment") and k != "payment_error"}
                if result.get("payment_error"):  # 접수는 됐으나 납부서를 다 받지 못했다
                    item.status, item.message = "incomplete", result["payment_error"]
                if result.get("rename_error"):  # 접수증·납부서 이름을 바꾸지 못했다(docs/handoff-renamer.md)
                    item.status = "incomplete"
                    item.message = " / ".join(m for m in (item.message, result["rename_error"]) if m)
                if item.attachments:
                    _attach(item, result["receipt_no"])
            else:
                item.status, item.message = _failure(error, "홈택스 신고를 마치지 못했습니다.")
        print(f"STEP [{index}/{total}] {item.status} {item.message}".rstrip(), flush=True)
    for item in items:
        if item.site != "wetax" or item.status != "submitted" or checkpoint.cancel_requested():
            continue
        path = Path(item.path)
        print(f"STEP 위택스 납부서(가상계좌 대기 최대 {wait_minutes:g}분): {path.name}", flush=True)
        code, result, error = _run(["wetax.slip", str(path), str(out_dir or path.parent), "--wait", f"{wait_minutes:g}"])
        if code == 0 and result and result.get("status") == "saved":
            item.status, item.files = "saved", {"payment": result["payment"]}
            if result.get("rename_error"):
                item.status, item.message = "incomplete", result["rename_error"]
        else:
            item.message = (error or "납부서를 받지 못했습니다.") + f" 나중에 py -m wetax.slip \"{path}\" 로 다시 받으세요."
    return items


def _attach(item: Item, receipt_no: str) -> None:
    """접수된 신고에 첨부서류를 낸다. 실패해도 신고는 접수됐으므로 상태만 「후속 확인」으로 둔다."""
    print(f"STEP 첨부서류 제출: {', '.join(Path(p).name for p in item.attachments)}", flush=True)
    code, result, error = _run(["hometax.attach", item.tax, item.path, *item.attachments, "--receipt", receipt_no])
    if code == 0 and (result or {}).get("status") == "submitted":
        item.files["attachments"] = ", ".join(Path(p).name for p in item.attachments)
        return
    reason = f"첨부서류를 내지 못했습니다: {error or '결과를 읽지 못했습니다.'} 홈택스 「신고 부속·증빙서류 제출」에서 확인하세요."
    item.status = "incomplete"
    item.message = f"{item.message} / {reason}" if item.message else reason


def _failure(error: str, default: str) -> tuple[str, str]:
    """홈택스 경고 확인 창에서 멈춘 파일은 실패와 구별한다(사람이 경고를 보고 직접 제출할지 정한다)."""
    if error.startswith(WARNING_PREFIX):
        return "warning", error
    if "제출 여부를 모릅니다" in error or "잠금 파일이 남음" in error:  # 제출 단계에서 멈춤: 실패가 아니라 확인 필요
        return "unknown", error
    return "failed", error or default


def check_command(item: Item) -> list[str]:
    """검증만 할 때 부르는 명령. 두 사이트 모두 prepare(로그인·올리기·검증·미제출 목록)이며 제출하지 않는다."""
    if item.site == "wetax":
        return ["wetax.conversion", "prepare", item.path, "--browser", "chrome"]
    return ["hometax.conversion", "prepare", item.tax, item.path]


def check(paths: list[Path], pairs=()) -> list[Item]:
    """`--check`: 신고 직전(검증 통과·미제출 한 건)까지만 확인한다. 제출·납부서 명령은 부르지 않는다."""
    items = plan(paths, pairs)
    total = len(items)
    for index, item in enumerate(items, 1):
        site = "위택스" if item.site == "wetax" else "홈택스"
        print(f"STEP [{index}/{total}] {site} {item.tax} 검증(제출 안 함): {Path(item.path).name}", flush=True)
        for pdf in item.attachments:
            print(f"  접수 뒤 첨부: {Path(pdf).name}", flush=True)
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
    out_dir, wait, check_only, auto_submit = None, 20.0, False, False
    paths: list[Path] = []
    pairs: list[tuple[Path, Path]] = []
    rest = list(argv)
    while rest:
        arg = rest.pop(0)
        if arg in ("--out", "--wait", "--attach") and len(rest) < (2 if arg == "--attach" else 1):
            print(__doc__)
            return 2
        if arg == "--out":
            out_dir = Path(rest.pop(0))
        elif arg == "--wait":
            wait = float(rest.pop(0))
        elif arg == "--check":
            check_only = True
        elif arg == "--auto-submit":
            auto_submit = True
        elif arg == "--attach":
            pairs.append((Path(rest.pop(0)), Path(rest.pop(0))))
        else:
            paths.append(Path(arg))
    if not paths:
        print(__doc__)
        return 2
    try:
        items = check(paths, pairs) if check_only else run(paths, out_dir, wait, pairs, auto_submit)
    except (OSError, ValueError) as exc:
        print(f"ERROR {exc}")
        return 1
    print("RESULT " + json.dumps({"items": [asdict(item) for item in items], "check": check_only},
                                 ensure_ascii=False))
    done = "checked" if check_only else "saved"
    return 0 if all(item.status == done for item in items) else 1


if __name__ == "__main__":
    import runtime_env  # 전용 환경(.venv)이 아니면 그리로 다시 실행하고, 없거나 맞지 않으면 시작 전에 멈춘다

    code = runtime_env.run_in_env("hometax.batch", sys.argv[1:])
    sys.exit(main(sys.argv[1:]) if code is None else code)
