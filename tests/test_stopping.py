"""취소는 「제출 대기」를 정상 종료 길로 멈추고, 멈춘 파일은 사용자가 고를 때만 푼다(2026-12-11 검토)."""
from __future__ import annotations

import hashlib
import json

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from hometax import batch, checkpoint
from submit_ui import batch as ui_batch, hometax as ui_hometax, stopping
from submit_ui.qt_app import configure_application
from wetax import conversion as wetax_conversion

WAITING = "STEP [1/2] 홈택스 양도소득세 신고: a.01\n  STEP 제출 대기(사용자가 직접 제출)\n"


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    configure_application(instance)
    return instance


def test_cancel_file_name_is_shared_by_hometax_wetax_and_the_windows():
    assert wetax_conversion.CANCEL_ENV == checkpoint.CANCEL_ENV == stopping.CANCEL_ENV


def test_waiting_for_user_is_only_the_latest_wait_not_a_finished_one():
    assert stopping.waiting_for_user(WAITING)
    assert not stopping.waiting_for_user(WAITING + "  STEP 접수 확인(사용자 제출)\n")
    assert not stopping.waiting_for_user(WAITING + "STEP [1/2] saved\n")
    assert not stopping.waiting_for_user("STEP 파일 올리기\n")


def test_needs_check_is_recognised_from_either_program():
    assert stopping.needs_check("NEEDS_CHECK 홈택스\nERROR …")
    assert stopping.needs_check("ERROR 제출 단계에서 멈춰 제출 여부를 모릅니다. …")
    assert stopping.needs_check("ERROR 다른 위택스 작업이 진행 중이거나 이전 작업이 중단되었습니다(잠금 파일이 남음).")
    assert not stopping.needs_check("ERROR 검증 오류: 형식 1명")


class Running:
    def __init__(self, log):
        self.log = log

    def state(self):
        return ui_batch.QProcess.ProcessState.Running

    def processId(self):
        return 4321

    def kill(self):
        self.log.append("kill")


def test_hometax_cancel_while_waiting_asks_the_command_to_stop_instead_of_killing(app, tmp_path, monkeypatch):
    window = ui_hometax.HometaxDialog("양도소득세")
    log = []
    timers = []
    monkeypatch.setattr(ui_hometax.QTimer, "singleShot", lambda ms, fn: timers.append(fn))
    window.process = Running(log)
    window.output = WAITING
    window.cancel_file = str(tmp_path / "cancel")
    window.cancel()
    assert (tmp_path / "cancel").exists() and log == []  # 정상 종료 길: 되돌림이 돈다
    timers[0]()  # 그래도 끝나지 않으면 그때 끝낸다
    assert log == ["kill"]
    window.deleteLater()


def test_batch_cancel_while_waiting_asks_first_then_ends_the_tree(app, tmp_path, monkeypatch):
    window = ui_batch.BatchDialog()
    log = []
    timers = []
    monkeypatch.setattr(ui_batch.QTimer, "singleShot", lambda ms, fn: timers.append(fn))
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: log.append(args[0]))
    window.process = Running(log)
    window.stage, window.output, window.cancel_file = "batch", WAITING, str(tmp_path / "cancel")
    window.cancel()
    assert (tmp_path / "cancel").exists() and log == []
    timers[0]()
    assert log == ["taskkill", "kill"]
    window.deleteLater()


def test_stuck_file_is_released_only_when_the_user_says_it_was_not_accepted(app, tmp_path, monkeypatch):
    window = ui_hometax.HometaxDialog("양도소득세")
    filing = tmp_path / "a.01"
    filing.write_bytes(b"01C116300")
    window.path.setText(str(filing))
    ran = []
    monkeypatch.setattr(ui_hometax, "python_command", lambda: ["py"])
    monkeypatch.setattr(stopping.subprocess, "run",
                        lambda command, **kwargs: ran.append(command) or type("Done", (), {"stdout": "풀었습니다.\nRESULT {}\n"})())
    for answer, expected in ((QMessageBox.StandardButton.No, 0), (QMessageBox.StandardButton.Yes, 1)):
        monkeypatch.setattr(QMessageBox, "question", lambda *args, answer=answer: answer)
        window.step = "신고"
        window.cancelled = False
        window.output = "NEEDS_CHECK 홈택스\nERROR 제출 단계에서 멈춰 제출 여부를 모릅니다.\n"
        window.process_finished(1, None)
        assert len(ran) == expected
    assert ran[0][-3:] == ["hometax.conversion", "release", str(filing)]
    window.deleteLater()


def test_wetax_release_clears_a_stuck_record_and_lock_but_never_an_accepted_one(tmp_path):
    filing = tmp_path / "가상.Y13"
    filing.write_bytes(b"x")
    sha = hashlib.sha256(b"x").hexdigest()
    state_file = tmp_path / "chrome-session.json"
    lock = tmp_path / "chrome-session.json.lock"
    state_file.write_text(json.dumps({"status": "submitting", "history": {sha: {"status": "submitting"}}}), encoding="utf-8")
    lock.write_text("")
    wetax_conversion.release(filing, tmp_path)
    assert sha not in json.loads(state_file.read_text(encoding="utf-8"))["history"] and not lock.exists()
    state_file.write_text(json.dumps({"history": {sha: {"status": "submitted"}}}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="풀지 않습니다"):
        wetax_conversion.release(filing, tmp_path)
    with pytest.raises(RuntimeError, match="풀 것이 없습니다"):
        wetax_conversion.release(_other(tmp_path), tmp_path)


def test_wetax_release_also_clears_the_ego_validation_record(tmp_path):
    """Ego Lite 검증도 「확인 필요」를 남길 수 있다. 한쪽에 접수 기록이 있으면 어느 쪽도 풀지 않는다."""
    filing = tmp_path / "가상.Y13"
    filing.write_bytes(b"x")
    sha = hashlib.sha256(b"x").hexdigest()
    ego, chrome = tmp_path / "session.json", tmp_path / "chrome-session.json"
    stuck = json.dumps({"status": "submitting", "history": {sha: {"status": "submitting"}}})
    ego.write_text(stuck, encoding="utf-8")
    (tmp_path / "session.json.lock").write_text("")
    wetax_conversion.release(filing, tmp_path)
    assert sha not in json.loads(ego.read_text(encoding="utf-8"))["history"] and not (tmp_path / "session.json.lock").exists()
    ego.write_text(stuck, encoding="utf-8")
    chrome.write_text(json.dumps({"history": {sha: {"status": "submitted"}}}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="풀지 않습니다"):
        wetax_conversion.release(filing, tmp_path)
    assert ego.read_text(encoding="utf-8") == stuck


def test_wetax_release_keeps_the_mark_of_the_other_filing_that_left_the_lock(tmp_path):
    """강제로 끊긴 A의 잠금을 B를 진행하다가 풀어도, A는 「확인 필요」로 남아 다음에 막힌다."""
    filing, cut = tmp_path / "가상.Y13", "a" * 64
    filing.write_bytes(b"x")
    state_file, lock = tmp_path / "chrome-session.json", tmp_path / "chrome-session.json.lock"
    lock.write_text(json.dumps({"sha256": cut, "filing": "끊긴.Y13"}), encoding="utf-8")
    message = wetax_conversion.release(filing, tmp_path)
    history = json.loads(state_file.read_text(encoding="utf-8"))["history"]
    assert history[cut]["status"] == "submitting" and list(history) == [cut] and not lock.exists()
    assert "끊긴.Y13" in message
    state_file.write_text(json.dumps({"history": {cut: {"status": "submitted"}}}), encoding="utf-8")
    lock.write_text(json.dumps({"sha256": cut, "filing": "끊긴.Y13"}), encoding="utf-8")
    wetax_conversion.release(filing, tmp_path)
    assert json.loads(state_file.read_text(encoding="utf-8"))["history"][cut]["status"] == "submitted"  # 접수 기록은 그대로
    lock.write_text("깨진 글", encoding="utf-8")
    wetax_conversion.release(filing, tmp_path)
    assert not lock.exists()


def test_release_question_names_the_filing_and_the_step(app, monkeypatch):
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: asked.append(args) or QMessageBox.StandardButton.No)
    assert stopping.ask_release(None, "위택스 신고", "위택스", ["py", "-m", "wetax.conversion", "release", "C:/가상/가상인.Y13"]) is None
    assert "확인 필요 풀기" in asked[0][1] and "가상인.Y13" in asked[0][2] and asked[0][-1] == QMessageBox.StandardButton.No


def _other(tmp_path):
    other = tmp_path / "다른.Y13"
    other.write_bytes(b"y")
    return other


def test_wetax_uses_the_cancel_file_given_by_the_window(tmp_path, monkeypatch):
    source = tmp_path / "가상.Y13"
    source.write_bytes(b"\r\n".join(prefix.ljust(size, b" ") for prefix, size in (
        (b"01C116300", 161), (b"02C116300", 962), (b"03C116300", 250),
    )) + b"\r\n")
    monkeypatch.setenv(checkpoint.CANCEL_ENV, str(tmp_path / "cancel"))
    assert wetax_conversion.configuration("run", source, root=tmp_path)["cancel_file"] == str(tmp_path / "cancel")


def test_batch_stops_before_the_next_filing_once_cancelled_and_marks_unknown(tmp_path, monkeypatch):
    first, second = tmp_path / "a.01", tmp_path / "b.01"
    first.write_bytes(b"01C116300" + b" " * 20)
    second.write_bytes(b"01C116300" + b" " * 20)
    cancel = tmp_path / "cancel"
    monkeypatch.setenv(checkpoint.CANCEL_ENV, str(cancel))
    calls = []

    def fake(args):
        calls.append(args)
        cancel.touch()  # 첫 건을 기다리다 사용자가 취소했다
        return 1, None, "취소했습니다. 제출 단계에서 멈춰 제출 여부를 모릅니다."

    monkeypatch.setattr(batch, "_run", fake)
    items = batch.run([first, second])
    assert len(calls) == 1
    assert [i.status for i in items] == ["unknown", "pending"]


# ---- 제출 전 대조(파일·화면)의 「다름」·「확인 못 함」을 신고 창 요약에 눈에 띄게 보인다(2026-12-23) ----

COMPARED = ("STEP 미제출 목록 확인\nSTEP 파일·화면 대조\n대조 성명: 파일 「가상갑」 / 화면 「가상갑」 → 같음\n"
            "대조 과세표준: 파일 1,000원 / 화면 2,000원 → ★ 다름 ★ 제출 단추를 누르기 전에 확인하세요\n"
            "STEP 제출 대기(사용자가 직접 제출)\n")


def test_compare_alerts_are_the_lines_of_the_latest_comparison_that_are_not_same():
    from hometax import conversion
    from pathlib import Path

    assert stopping.COMPARE_STEP == conversion.COMPARE_STEP  # 프로그램이 내는 줄과 창이 찾는 줄이 같아야 한다
    assert stopping.COMPARE_PREFIX == conversion.COMPARE_PREFIX
    workflow = (Path(conversion.__file__).parents[1] / "wetax" / "workflow.mjs").read_text(encoding="utf-8")
    assert f'COMPARE_STEP = "{stopping.COMPARE_STEP}"' in workflow and f"`{stopping.COMPARE_PREFIX}성명" in workflow
    assert stopping.compare_alerts(COMPARED) == [
        "대조 과세표준: 파일 1,000원 / 화면 2,000원 → ★ 다름 ★ 제출 단추를 누르기 전에 확인하세요"]
    assert stopping.compare_alerts(COMPARED.replace("2,000원 → ★ 다름 ★ 제출 단추를 누르기 전에 확인하세요", "1,000원 → 같음")) == []
    assert stopping.compare_alerts("STEP 파일 올리기\n") == []
    indented = COMPARED.replace("\n", "\n  ")  # 일괄 신고는 하위 명령의 줄을 들여쓴다
    assert len(stopping.compare_alerts(indented)) == 1
    later = COMPARED + "STEP 파일·화면 대조\n대조 성명: 파일 「가상을」 / 화면 「가상을」 → 같음\n"
    assert stopping.compare_alerts(later) == []  # 다음 건의 대조가 시작되면 앞 건의 표시는 쓰지 않는다
    assert stopping.compare_alerts(COMPARED[:COMPARED.index("★ 다름")]) == []  # 덜 온 줄은 다 온 뒤에 본다


def test_hometax_window_shows_a_difference_in_the_summary_while_waiting(app, tmp_path):
    from PySide6.QtCore import QByteArray

    dialog = ui_hometax.HometaxDialog("양도소득세")
    dialog.process = type("P", (), {"readAllStandardOutput": lambda self: QByteArray(COMPARED.encode("utf-8"))})()
    dialog.read_output()
    assert "다름" in dialog.summary.text() and "과세표준" in dialog.summary.text()
    assert "제출 단추를 누르기 전" in dialog.summary.text()
    assert "같음" not in dialog.summary.text()  # 같은 줄은 요약에 올리지 않는다
    dialog.process = None
    dialog.deleteLater()


# ---- 앞 신고의 경고가 다음 신고에 남지 않는다(2026-12-23 PR 13 검토) ----

STOPPED = ("STEP 미제출 목록 확인\nSTEP 파일·화면 대조\n"
           "대조 성명: 파일 「가상갑」 / 화면 「가상을」 → ★ 다름 ★ 제출 단추를 누르기 전에 확인하세요\n"
           "대조 과세표준: 파일 1,000원 / 화면 1,000원 → 같음\nERROR 신고 파일의 신고인(가상갑)과 … 다릅니다.\n")
ALL_SAME = ("STEP 미제출 목록 확인\nSTEP 파일·화면 대조\n대조 성명: 파일 「가상갑」 / 화면 「가상갑」 → 같음\n"
            "대조 과세표준: 파일 1,000원 / 화면 1,000원 → 같음\nSTEP 제출 대기(사용자가 직접 제출)\n")


def feed(dialog, text: str) -> None:
    """하위 명령이 낸 글자를 창이 읽게 한다(프로세스 대역)."""
    from PySide6.QtCore import QByteArray

    dialog.process = type("P", (), {"readAllStandardOutput": lambda self: QByteArray(text.encode("utf-8"))})()
    dialog.read_output()
    dialog.process = None


def begin(dialog) -> None:
    """새 신고를 시작할 때 창이 하는 일 가운데 이 시험에 필요한 것(실제 프로세스는 띄우지 않는다)."""
    stopping.reset_compare_alert(dialog)
    dialog.output = ""


def make_dialog(kind: str):
    from submit_ui import wetax as ui_wetax

    return {"hometax": lambda: ui_hometax.HometaxDialog("양도소득세"), "wetax": ui_wetax.WetaxDialog,
            "batch": ui_batch.BatchDialog}[kind]()


@pytest.mark.parametrize("kind", ["hometax", "wetax", "batch"])
@pytest.mark.parametrize("through_start", [True, False])
def test_a_difference_from_the_previous_filing_is_gone_when_the_next_one_is_all_same(app, monkeypatch, kind, through_start):
    """「다름」으로 끝남 → 다시 진행해 모두 같음: 제출 대기 중 요약에 앞 신고의 「다름」이 보이면 안 된다."""
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    dialog = make_dialog(kind)
    dialog.output = ""
    feed(dialog, STOPPED)
    assert "다름" in dialog.summary.text() and "가상을" in dialog.summary.text()
    if kind == "batch":
        dialog.stage, dialog.cancelled = "batch", True
        dialog.process_finished(1, None)
    else:
        dialog.cancelled, dialog.config, dialog.step = False, None, "신고"
        dialog.process_finished(1, None)
    assert "가상을" in dialog.log.toPlainText()  # 멈춘 사실은 기록에 남는다
    if through_start:
        begin(dialog)
        assert "다름" not in dialog.summary.text()  # 새 신고를 시작하는 순간 지운다
    else:
        dialog.output = ""  # 시작 길을 거치지 않아도(출력만 새로 시작) 다음 출력이 오면 지운다
    feed(dialog, ALL_SAME)
    assert "다름" not in dialog.summary.text() and "가상을" not in dialog.summary.text()
    assert "color" not in dialog.summary.styleSheet()
    dialog.deleteLater()


@pytest.mark.parametrize("kind", ["hometax", "wetax", "batch"])
def test_the_current_alert_stays_while_waiting_and_comes_back_for_the_same_text_next_time(app, kind):
    dialog = make_dialog(kind)
    begin(dialog)
    feed(dialog, COMPARED)
    shown = dialog.summary.text()
    assert "다름" in shown and "color" in dialog.summary.styleSheet()
    feed(dialog, "  아직 기다리는 중\n")  # 제출 대기 중 다른 줄이 와도 지금 신고의 경고는 남는다
    assert dialog.summary.text() == shown and "color" in dialog.summary.styleSheet()
    dialog.summary.setText("접수 완료 · 접수번호 1")  # 끝나서 결과 요약으로 바뀌었다
    stopping.clear_compare_alert(dialog)
    begin(dialog)
    assert dialog.summary.text() == "접수 완료 · 접수번호 1"  # 경고가 아닌 요약은 지우지 않는다
    feed(dialog, COMPARED)  # 같은 내용의 경고가 다시 나오면 다시 보인다
    assert dialog.summary.text() == shown and "color" in dialog.summary.styleSheet()
    dialog.deleteLater()


def test_batch_drops_the_previous_items_alert_when_the_next_item_starts_but_keeps_it_in_the_result(app, monkeypatch):
    monkeypatch.setattr(ui_batch.QDesktopServices, "openUrl", lambda url: None)
    dialog = ui_batch.BatchDialog()
    begin(dialog)
    first = "STEP [1/2] 위택스 지방소득세 신고: a.Y13\n" + "".join(f"  {line}\n" for line in STOPPED.splitlines())
    feed(dialog, first)
    assert "가상을" in dialog.summary.text()  # 지금 건의 경고
    feed(dialog, "STEP [1/2] failed 신고 파일의 신고인(가상갑)과 위택스 신고 목록의 성명(가상을)이 다릅니다.\n"
                 "STEP [2/2] 홈택스 양도소득세 신고: a.01\n  STEP 파일 올리기\n")
    assert "다름" not in dialog.summary.text() and "가상을" not in dialog.summary.text()  # 다음 건으로 넘어갔다
    second = "".join(f"  {line}\n" for line in COMPARED.splitlines())
    feed(dialog, second)
    assert "과세표준" in dialog.summary.text() and "다름" in dialog.summary.text()
    feed(dialog, "  아직 기다리는 중\n")
    assert "다름" in dialog.summary.text()  # 지금 건의 경고는 제출 대기 중에 사라지지 않는다
    dialog.stage, dialog.cancelled = "batch", False
    feed(dialog, 'RESULT ' + json.dumps({"items": [
        {"path": "a.Y13", "status": "failed", "message": "신고 파일의 신고인(가상갑)과 위택스 신고 목록의 성명(가상을)이 다릅니다."},
        {"path": "a.01", "status": "saved", "message": ""}], "check": False}, ensure_ascii=False) + "\n")
    dialog.process_finished(1, None)
    assert "실패 · a.Y13" in dialog.summary.text() and "가상을" in dialog.summary.text()  # 앞 건이 멈춘 사실은 결과에 남는다
    assert "color" not in dialog.summary.styleSheet()
    dialog.deleteLater()
