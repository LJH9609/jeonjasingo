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


def key(row, marker: str = "") -> dict:
    """파일과 맞는 것을 확인한 제출 목록 줄. 주민등록번호 앞자리는 값 대신 화면 표식(marker)을 섞은 지문만 남긴다."""
    names = ("name", "period", "kind", "form", "filing_type", "status", "tax_base", "payable")
    front = hashlib.sha256(f"{marker}:{row.id_front}".encode()).hexdigest() if row.id_front else ""
    return {name: getattr(row, name) for name in names} | {"id_front_digest": front}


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


CANCEL_ENV = "YANGDOSEOKSA_CANCEL_FILE"  # 신고 창이 이 파일을 만들면 「제출 대기」가 정상 종료 길(되돌림 포함)로 멈춘다
NEEDS_CHECK = "NEEDS_CHECK"  # 화면이 「제출 여부 확인 필요」를 알아보는 표식(출력 줄 머리)
NEEDS_CHECK_TEXT = ("이 파일은 제출 단계에서 멈춰 제출 여부를 모릅니다. 홈택스 「신고내역 조회」에서 접수됐는지 확인하세요. "
                    "접수되지 않은 것을 확인했으면 신고 창에서 「확인 필요 풀기」를 고르거나 "
                    "`py -m hometax.conversion release <신고파일>`로 풀고 다시 진행합니다. 자동 재제출하지 않습니다.")


# 제출 단추를 누르기 직전의 파일·화면 대조 줄(hometax.conversion.compare_with_file, wetax/workflow.mjs compareOwner).
# 신고 창(submit_ui.stopping)이 이 머리말로 줄을 찾아 「같음」이 아닌 것을 눈에 띄게 보인다(2026-12-23).
COMPARE_STEP = "STEP 파일·화면 대조"  # 「STEP 제출」 문구를 넣지 않는다(화면이 그 문구로 제출 뒤 취소를 경고한다)
COMPARE_PREFIX = "대조 "
COMPARE_SAME = "같음"


class NeedsCheck(RuntimeError):
    """제출 단계에서 멈춰 제출 여부를 모른다. 사람이 홈택스에서 확인하고 풀어야 한다."""


def cancel_requested() -> bool:
    path = os.environ.get(CANCEL_ENV, "").strip()
    return bool(path) and Path(path).exists()


def assert_not_submitted(state: dict, sha256: str) -> None:
    status = state.get("history", {}).get(sha256, {}).get("status")
    if status == "submitting":
        raise NeedsCheck(NEEDS_CHECK_TEXT)
    if status == "submitted":
        raise RuntimeError("이 파일은 이미 접수됐습니다. 홈택스 신고내역을 확인하세요. 자동 재제출하지 않습니다.")


def release(sha256: str) -> str:
    """사용자가 홈택스에서 접수되지 않은 것을 확인한 뒤 고른 경우에만 부른다. submitting만 푼다(접수된 기록은 풀지 않는다)."""
    with locked():
        state = read()
        status = state.get("history", {}).get(sha256, {}).get("status")
        if status != "submitting":
            raise RuntimeError("이 파일은 「제출 여부 확인 필요」 상태가 아닙니다. 풀 것이 없습니다." if status is None else
                               "이 파일은 접수 기록이 있어 풀지 않습니다. 홈택스 신고내역을 확인하세요.")
        state["history"].pop(sha256)
        write(state)
    return "확인 필요를 풀었습니다. 다시 진행할 수 있습니다."


def forget(state: dict) -> None:
    """앞 실행이 남긴 파일·제출 목록 짝을 지운다. 제출 이력(history)은 건드리지 않는다."""
    if state.pop("active", None) is not None:
        write(state)


def remember(state: dict, sha256: str, row, page) -> None:
    """확인이 끝난 짝만 적는다. 화면의 줄이 올린 파일과 맞는 것을 본 뒤(conversion._our_row)에만 부른다."""
    marker = uuid.uuid4().hex
    page.evaluate("value => { document.documentElement.dataset.yangdoseoksaHometax = value; }", marker)
    state["active"] = {"sha256": sha256, "row": key(row, marker), "marker": marker}
    write(state)


def assert_current(state: dict, sha256: str, row, page) -> None:
    active = state.get("active", {})
    if active.get("sha256") != sha256 or active.get("row") != key(row, active.get("marker") or ""):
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
