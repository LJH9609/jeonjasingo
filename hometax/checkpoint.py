"""검증한 파일·화면의 결합과 제출 중단 이력. 실제 고객 정보는 로컬에만 보관한다."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid


def root() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "yangdoseoksa" / "hometax"


def digest(filing: Path) -> str:
    return hashlib.sha256(filing.read_bytes()).hexdigest()


def key(row) -> dict:
    return {name: getattr(row, name) for name in ("name", "period", "form", "status", "tax_base", "payable")}


def read() -> dict:
    path = root() / "automation.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def write(state: dict) -> None:
    folder = root()
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as temporary:
        json.dump(state, temporary, ensure_ascii=False)
        name = temporary.name
    os.replace(name, folder / "automation.json")


@contextmanager
def locked():
    import msvcrt
    folder = root()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "automation.lock").open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("다른 홈택스 신고 작업이 진행 중입니다.") from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def assert_not_submitted(state: dict, sha256: str) -> None:
    if state.get("history", {}).get(sha256, {}).get("status") in ("submitting", "submitted"):
        raise RuntimeError("이 파일은 제출했거나 접수 여부가 불명확합니다. 홈택스 신고내역을 확인하세요. 자동 재제출하지 않습니다.")


def remember(state: dict, sha256: str, row, page) -> None:
    marker = uuid.uuid4().hex
    page.evaluate("value => { document.documentElement.dataset.yangdoseoksaHometax = value; }", marker)
    state["active"] = {"sha256": sha256, "row": key(row), "marker": marker}
    write(state)


def assert_current(state: dict, sha256: str, row, page) -> None:
    active = state.get("active", {})
    if active.get("sha256") != sha256 or active.get("row") != key(row):
        raise RuntimeError("선택한 파일과 제출 목록의 검증 기록이 일치하지 않습니다. 다시 검증하세요.")
    marker = page.evaluate("() => document.documentElement.dataset.yangdoseoksaHometax || ''")
    if not active.get("marker") or marker != active["marker"]:
        raise RuntimeError("검증한 홈택스 화면이 바뀌었습니다. 다시 검증하세요.")


def mark_submitting(state: dict, sha256: str) -> None:
    state.setdefault("history", {})[sha256] = {"status": "submitting"}
    write(state)


def mark_submitted(state: dict, sha256: str, number: str) -> None:
    state.setdefault("history", {})[sha256] = {"status": "submitted", "receipt_no": number}
    write(state)
