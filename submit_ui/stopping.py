"""신고 창의 취소와 「제출 여부 확인 필요」 풀기(2026-12-11 검토).

취소: 「제출 대기」 중이면 프로세스를 바로 끝내지 않고 취소 파일(환경변수 YANGDOSEOKSA_CANCEL_FILE)을 만들어 정상 종료
길을 타게 한다. 그 길은 사용자가 제출 단추를 누르기 전인 것이 확실할 때만 이력을 되돌린다(hometax.conversion·wetax
runtime). GRACE_MS 안에 끝나지 않으면 그때 강제로 끝낸다.

풀기: 제출 단계에서 멈춰 제출 여부를 모르는 파일은 다음 실행 때 「확인 필요」로 막힌다. 사용자가 홈택스·위택스 신고내역에서
접수되지 않은 것을 직접 확인했다고 고를 때만 `release` 명령으로 푼다. 프로그램이 스스로 미제출로 되돌리지 않는다.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import uuid
from pathlib import Path

from PySide6.QtWidgets import QMessageBox

from hometax.checkpoint import CANCEL_ENV, COMPARE_PREFIX, COMPARE_SAME, COMPARE_STEP, NEEDS_CHECK

ROOT = Path(__file__).resolve().parents[1]
GRACE_MS = 30000
NEEDS_CHECK_PHRASES = ("제출 여부를 모릅니다", "잠금 파일이 남음")


def new_cancel_file() -> str:
    """이번 실행만의 취소 파일 경로(아직 없는 파일)."""
    return str(Path(tempfile.gettempdir()) / f"jeonjasingo-cancel-{uuid.uuid4().hex}")


def waiting_for_user(output: str) -> bool:
    """지금 「제출 대기」 중인가: 마지막 「STEP 제출 대기」 뒤에 접수 확인이나 다음 건(일괄의 「STEP [」)이 없다."""
    at = output.rfind("STEP 제출 대기")
    return at >= 0 and output.rfind("STEP 접수 확인") < at and output.rfind("STEP [") < at


def needs_check(output: str) -> bool:
    return NEEDS_CHECK in output or any(phrase in output for phrase in NEEDS_CHECK_PHRASES)


def ask_release(parent, title: str, site: str, command: list[str]) -> str | None:
    """사용자에게 물어 「예」일 때만 command(release)를 돌린다. 결과 문구(실패면 사유), 「아니요」면 None."""
    answer = QMessageBox.question(
        parent, f"{title} — 확인 필요 풀기",
        f"신고 파일: {Path(command[-1]).name}\n\n이 신고 파일은 제출 단계에서 멈춰 제출 여부를 모릅니다.\n\n"
        f"{site} 신고내역에서 이 신고가 접수되지 않은 것을 직접 확인했습니까?\n"
        "「예」를 누르면 「확인 필요」를 풀고 다시 진행할 수 있습니다. 확인하지 않았으면 「아니요」를 누르세요.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
    if answer != QMessageBox.StandardButton.Yes:
        return None
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop(CANCEL_ENV, None)
    done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, encoding="utf-8", errors="replace",
                          timeout=60)
    lines = [line for line in done.stdout.splitlines() if line.strip() and not line.startswith("RESULT ")]
    return "\n".join(line[6:] if line.startswith("ERROR ") else line for line in lines) or "결과를 읽지 못했습니다."


ALERT_STYLE = "color:#b00020;font-weight:bold;"


def compare_alerts(output: str) -> list[str]:
    """지금 건의 「파일·화면 대조」 줄 가운데 「같음」이 아닌 것(다름·확인 못 함). 덜 온 마지막 줄은 보지 않는다.
    일괄 신고에서 그 대조 뒤에 건의 끝이나 다음 건의 시작(「STEP [」)이 나왔으면 앞 건의 것이므로 쓰지 않는다."""
    at = output.rfind(COMPARE_STEP)
    if at < 0 or output.rfind("STEP [") > at:
        return []
    block = output[at:]
    lines = block.splitlines()
    if not block.endswith("\n"):
        lines = lines[:-1]
    found = []
    for line in (line.strip() for line in lines[1:]):
        if not line.startswith(COMPARE_PREFIX):
            break
        if not line.endswith(COMPARE_SAME):
            found.append(line)
    return found


def _showing_alert(dialog) -> bool:
    """요약에 지금 떠 있는 글자가 이 창이 올린 대조 경고인가."""
    shown = getattr(dialog, "compare_alert", "")
    return bool(shown) and dialog.summary.text() == shown


def show_compare_alerts(dialog) -> None:
    """신고 창의 요약에 지금 건의 대조 결과 가운데 다름·확인 못 함을 붉은 글자로 올린다(사용자가 제출 단추를 누르기
    전에 보게). 지금 건에 올릴 것이 없으면(모두 같음, 새 신고의 출력, 일괄의 다음 건) 앞에 올린 경고를 글자까지 지운다.
    지금 건의 경고는 같은 건의 다른 줄이 더 와도 그대로 둔다."""
    alerts = compare_alerts(dialog.output)
    if not alerts:
        reset_compare_alert(dialog)
        return
    text = "⚠ 제출 단추를 누르기 전에 확인하세요(신고 파일과 화면 대조)\n" + "\n".join(alerts)
    if _showing_alert(dialog) and dialog.compare_alert == text:
        return
    dialog.summary.setText(text)
    dialog.summary.setStyleSheet(ALERT_STYLE)
    dialog.compare_alert = text


def reset_compare_alert(dialog) -> None:
    """새 신고를 시작할 때: 앞 신고의 대조 경고가 요약에 남아 있으면 글자까지 지운다. 다른 요약은 건드리지 않는다."""
    if _showing_alert(dialog):
        dialog.summary.setText("")
        dialog.summary.setStyleSheet("")
    dialog.compare_alert = ""


def clear_compare_alert(dialog) -> None:
    """작업이 끝나 결과 요약을 쓰기 전에 붉은 표시를 푼다. 멈춘 신고의 경고 글자는 다음 신고를 시작할 때까지 남는다."""
    dialog.summary.setStyleSheet("")
