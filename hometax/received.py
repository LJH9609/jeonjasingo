"""받은 접수증·납부서의 위치 기록(received_files.json). 양도석사가 사건에서 그 파일을 열 때 읽는다(읽기만 한다).

모양은 두 프로그램의 약속이다(docs/handoff-renamer.md 6절). 혼자 바꾸지 않는다.
- 접수번호가 제출 이력(automation.json)의 신고 파일 하나와 맞을 때만 적는다. 이름으로 짐작하지 않는다.
- 접수가 끝난 뒤의 덤이다. 적지 못해도 알리기만 하고 받기·제출의 결과는 바꾸지 않는다.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import time

from . import checkpoint
from .receipt_name import OUTPUT_KINDS, output_keys

VERSION = 1


def store() -> Path:
    return checkpoint.root() / "received_files.json"


@contextmanager
def _locked():
    """읽고 고쳐 쓰는 동안만 잠근다. 신고 전체를 잠그는 automation.lock과 따로 두어 서로 막지 않는다."""
    import msvcrt
    with (checkpoint.root() / "received_files.lock").open("a+b") as handle:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)  # 다른 쪽이 쓰는 중이면 10초까지 기다린다
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _read() -> list[dict]:
    """적혀 있는 목록. 깨진 파일은 새로 시작하고, 모르는 판은 덮어쓰지 않도록 멈춘다."""
    try:
        data = json.loads(store().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError:
        return []
    if isinstance(data, dict) and data.get("version") != VERSION:
        raise RuntimeError("모르는 판의 기록 파일입니다")
    files = data.get("files") if isinstance(data, dict) else None
    return [e for e in files if isinstance(e, dict) and isinstance(e.get("path"), str)] if isinstance(files, list) else []


def _write(files: list[dict]) -> None:
    """임시 파일에 다 쓴 뒤 바꾼다. 양도석사가 읽는 순간과 겹치면 바꾸기가 거절될 수 있어 몇 번 더 해 본다."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=checkpoint.root(), delete=False) as temporary:
        name = temporary.name
    try:
        Path(name).write_text(json.dumps({"version": VERSION, "files": files}, ensure_ascii=False), encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(name, store())
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.1)
    finally:
        Path(name).unlink(missing_ok=True)


def _filing_of(receipt_no: str) -> str | None:
    """이 접수번호로 접수된 신고 파일의 지문. 이력에 없거나 둘 이상이면 None."""
    found = [sha256 for sha256, entry in checkpoint.read().get("history", {}).items()
             if entry.get("status") == "submitted" and entry.get("receipt_no") == receipt_no]
    return found[0] if receipt_no and len(found) == 1 else None


def record(saved: dict, doubtful=()) -> None:
    """이름 바꾸기까지 끝난 saved(접수번호와 파일 경로)를 적는다. doubtful은 이 신고의 것인지 의심스러운 칸 이름이다.
    예외를 내지 않는다."""
    try:
        _record(saved, doubtful)
    except Exception as exc:
        print(f"받은 파일의 위치를 기록하지 못했습니다({type(exc).__name__}). 접수와 받은 파일에는 영향이 없습니다.",
              flush=True)


def _same(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _record(saved: dict, doubtful) -> None:
    sha256 = _filing_of(saved.get("receipt_no", ""))
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    new, here, partial = [], set(), {OUTPUT_KINDS["payment"]} if "payment_error" in saved else set()
    for key in output_keys(saved):
        kind = OUTPUT_KINDS[key.split("_")[0]]
        path = os.path.abspath(saved[key])
        if not os.path.isfile(path):
            partial.add(kind)
            continue
        here.add(_same(path))
        if key in doubtful:
            partial.add(kind)
        elif sha256:
            new.append({"sha256": sha256, "kind": kind, "path": path, "received_at": now})
    replaced = {entry["kind"] for entry in new} - partial  # 덜 받은 종류는 앞서 받은 기록을 지우지 않고 더한다
    with _locked():
        old = _read()
        # 같은 자리에 새 파일이 왔으면 옛 기록은 다른 신고의 파일을 가리키게 되므로 언제나 지운다.
        kept = [entry for entry in old if _same(entry["path"]) not in here
                and not (entry.get("sha256") == sha256 and entry.get("kind") in replaced)]
        if new or len(kept) != len(old):
            _write(kept + new)
