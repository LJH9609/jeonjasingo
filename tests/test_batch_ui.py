import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from submit_ui import batch as ui_batch
from submit_ui.qt_app import configure_application
from submit_ui.batch import BatchDialog, SplitDialog


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    configure_application(instance)
    return instance


@pytest.fixture
def dialog(app, tmp_path, monkeypatch):
    window = BatchDialog()
    for name in ("양도_가상.01", "지방소득세_가상.Y13"):
        (tmp_path / name).write_bytes(b"x")
        window.files.addItem(str(tmp_path / name))
    monkeypatch.setattr(ui_batch.QDesktopServices, "openUrl", lambda url: None)
    yield window
    window.deleteLater()


def test_command_passes_all_files_and_optional_folder(dialog, tmp_path):
    command = dialog.command()
    assert command[command.index("-m") + 1] == "hometax.batch"
    assert [arg for arg in command if arg.endswith((".01", ".Y13"))] == [str(p) for p in dialog.paths()]
    assert "--out" not in command
    dialog.out_dir.setText(str(tmp_path / "out"))
    assert dialog.command()[-2:] == ["--out", str(tmp_path / "out")]
    check = dialog.command(check=True)  # 검증만: 저장 폴더도 필요 없고 --check로만 실행한다
    assert check[check.index("-m") + 1:check.index("-m") + 3] == ["hometax.batch", "--check"]
    assert "--out" not in check


def test_summary_lists_each_file_status(dialog, tmp_path):
    pdf = tmp_path / "납부서.pdf"
    pdf.write_bytes(b"%PDF")
    items = [{"path": str(tmp_path / "지방소득세_가상.Y13"), "site": "wetax", "tax": "지방소득세", "status": "saved",
              "message": "", "files": {"payment": str(pdf)}},
             {"path": str(tmp_path / "양도_가상.01"), "site": "hometax", "tax": "양도소득세", "status": "failed",
              "message": "검증 오류", "files": {}}]
    dialog.output = "STEP x\nRESULT " + json.dumps({"items": items}, ensure_ascii=False) + "\n"
    dialog.process_finished(1, None)
    text = dialog.summary.text()
    assert "완료 · 지방소득세_가상.Y13" in text and "실패 · 양도_가상.01 — 검증 오류" in text


def test_cancel_ends_the_whole_process_tree(dialog, monkeypatch):
    killed = []

    class Running:
        def state(self):
            return ui_batch.QProcess.ProcessState.Running

        def processId(self):
            return 4321

        def kill(self):
            killed.append("parent")

    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: killed.append(args))
    dialog.process = Running()
    dialog.cancel()
    assert killed == [["taskkill", "/PID", "4321", "/T", "/F"], "parent"] and dialog.cancelled


# ---------- 스캔 나누기 ----------

def gift_filing(path: Path, name: str) -> Path:
    rrn = b"9001011234567"  # 가상 번호
    path.write_bytes(b"01G101500" + rrn + b" " * 36 + "대리인".encode("cp949").ljust(30) + b"\r\n"
                     + b"02G101500" + rrn + name.encode("cp949").ljust(30) + b"\r\n")
    return path


@pytest.fixture
def scan_dialog(app, tmp_path, monkeypatch):
    """가상일·가상이 증여세 신고 파일과 스캔 하나를 넣은 창. 프로세스는 띄우지 않고 명령만 기록한다."""
    window = BatchDialog()
    filings = [gift_filing(tmp_path / "증여_가상일.01", "가상일"), gift_filing(tmp_path / "증여_가상이.01", "가상이")]
    scan = tmp_path / "20261030_155357.pdf"
    scan.write_bytes(b"%PDF")
    assert window.add_paths([*filings, scan]) == []
    launched = []
    monkeypatch.setattr(window, "launch", lambda stage, command, message: launched.append((stage, command)))
    monkeypatch.setattr(ui_batch, "python_command", lambda: ["py", "-u"])
    window.launched, window.scan, window.filings = launched, scan, filings
    yield window
    window.deleteLater()


def finish(window, stage: str, result: dict | None, error: str = ""):
    window.stage = stage
    window.output = (f"ERROR {error}\n" if error else "") + (
        "RESULT " + json.dumps(result, ensure_ascii=False) + "\n" if result is not None else "")
    window.process_finished(0, None)


def preview(scan: Path, flags=()) -> dict:
    return {"scan": str(scan), "pages": 6, "digest": "ab" * 32, "flags": list(flags), "names": ["가상일", "가상이"],
            "people": [{"name": "가상일"}, {"name": "가상이"}], "spec": "가상일:1-2/3-4;가상이:5/6",
            "lines": ["가상일 신고서 1~2쪽: …", "가상일 첨부서류 3~4쪽: …"]}


def test_scan_is_listed_alone_and_never_mixed_with_attachments(app, tmp_path):
    window = BatchDialog()
    first, second, attachment = tmp_path / "스캔1.pdf", tmp_path / "스캔2.pdf", tmp_path / "가상일님_첨부서류.pdf"
    for path in (first, second, attachment):
        path.write_bytes(b"%PDF")
    assert window.add_paths([first]) == []
    assert window.files.item(0).text().startswith("[스캔(나눠서 첨부)]")
    rejected = window.add_paths([second, attachment])
    assert "한 번에 하나만" in rejected[0] and "함께 넣지 않습니다" in rejected[1] and window.files.count() == 1
    other = BatchDialog()
    assert other.add_paths([attachment]) == [] and "함께 넣지 않습니다" in other.add_paths([first])[0]
    window.deleteLater()
    other.deleteLater()


def test_starting_with_a_scan_first_asks_for_a_split_plan(scan_dialog, tmp_path):
    scan_dialog.out_dir.setText(str(tmp_path / "out"))
    scan_dialog.start()
    assert scan_dialog.launched == [("split", ["py", "-u", "-m", "hometax.split", str(scan_dialog.scan),
                                              *map(str, scan_dialog.filings), "--out", str(tmp_path / "out")])]


def test_approved_plan_is_split_then_attachments_replace_the_scan_and_filing_starts(scan_dialog, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(scan_dialog, "confirm_split", lambda result: shown.append(result) or "가상일:1-2/3-4;가상이:5/6")
    scan_dialog.start()
    finish(scan_dialog, "split", preview(scan_dialog.scan))
    stage, command = scan_dialog.launched[-1]
    assert stage == "apply" and shown and command[-4:] == ["--apply", "가상일:1-2/3-4;가상이:5/6", "--digest", "ab" * 32]

    written = []
    for name in ("가상일", "가상이"):
        for kind in ("신고서", "첨부서류"):
            path = tmp_path / f"{name}님_{kind}.pdf"
            path.write_bytes(b"%PDF")
            written.append({"name": name, "kind": kind, "path": str(path), "pages": [1], "reused": False})
    finish(scan_dialog, "apply", {"scan": str(scan_dialog.scan), "files": written})
    stage, command = scan_dialog.launched[-1]
    attachments = [str(tmp_path / "가상일님_첨부서류.pdf"), str(tmp_path / "가상이님_첨부서류.pdf")]
    assert stage == "batch" and command[command.index("-m") + 1] == "hometax.batch"
    assert command[command.index("-m") + 2:] == [*map(str, scan_dialog.filings), *attachments]
    assert str(scan_dialog.scan) not in command and "신고서.pdf" not in " ".join(command)
    assert [str(p) for p in scan_dialog.paths()] == [*map(str, scan_dialog.filings), *attachments]


def test_cancelled_or_failed_split_writes_and_submits_nothing(scan_dialog, monkeypatch):
    monkeypatch.setattr(scan_dialog, "confirm_split", lambda result: "")
    scan_dialog.start()
    finish(scan_dialog, "split", preview(scan_dialog.scan))
    assert [stage for stage, _ in scan_dialog.launched] == ["split"]
    assert "나누기를 취소했습니다" in scan_dialog.log.toPlainText()
    finish(scan_dialog, "split", None, "Windows OCR 한국어 언어팩이 없습니다")
    finish(scan_dialog, "apply", None, "쪽 범위가 스캔 6쪽을 한 번씩 모두 덮어야 합니다")
    assert [stage for stage, _ in scan_dialog.launched] == ["split"]
    assert str(scan_dialog.scan) in [str(p) for p in scan_dialog.paths()]  # 스캔은 목록에 그대로 남는다
    assert scan_dialog.log.toPlainText().count("제출한 것은 없습니다") == 3


def test_check_shows_the_plan_without_splitting_and_checks_the_filings(scan_dialog, monkeypatch):
    monkeypatch.setattr(scan_dialog, "confirm_split", lambda result: pytest.fail("검증에서는 나누기를 묻지 않는다"))
    scan_dialog.start(check=True)
    finish(scan_dialog, "split", preview(scan_dialog.scan, ["가상이: 신고서 뒤에 첨부서류 쪽이 없습니다."]))
    stage, command = scan_dialog.launched[-1]
    assert stage == "batch" and command[command.index("-m") + 1:] == ["hometax.batch", "--check", *map(str, scan_dialog.filings)]


def test_split_dialog_needs_an_explicit_ack_when_the_plan_has_flags(app, tmp_path):
    clean = SplitDialog(preview(tmp_path / "s.pdf"))
    assert clean.ack is None and clean.ok.isEnabled() and clean.chosen() == "가상일:1-2/3-4;가상이:5/6"
    clean.spec.setText("  ")
    assert not clean.ok.isEnabled()
    flagged = SplitDialog(preview(tmp_path / "s.pdf", ["가상이: 신고서 뒤에 첨부서류 쪽이 없습니다."]))
    assert flagged.ack is not None and not flagged.ok.isEnabled()
    flagged.ack.setChecked(True)
    assert flagged.ok.isEnabled()
    flagged.spec.setText("가상일:1-4/;가상이:5/6")
    assert flagged.chosen() == "가상일:1-4/;가상이:5/6"
    clean.deleteLater()
    flagged.deleteLater()


@pytest.mark.parametrize("text, problem", [
    ("가상일:1-4/;가상이:5/", "한 번씩 모두"),
    ("가상일:1-4/;남남:5/6", "신고인이 아닙니다"),
    ("가상일 1-4", "형식이 맞지 않습니다"),
])
def test_split_dialog_checks_an_edited_range_before_closing(app, tmp_path, text, problem):
    # 틀린 쪽 범위로 닫히면 나누기 명령이 실패하고 OCR부터 다시 해야 한다. 창에서 바로 알린다.
    dialog = SplitDialog(preview(tmp_path / "s.pdf"))
    dialog.spec.setText(text)
    dialog.accept()
    assert problem in dialog.problem.text() and dialog.result() != SplitDialog.DialogCode.Accepted
    dialog.spec.setText("가상일:1-4/;가상이:5/6")
    dialog.accept()
    assert dialog.result() == SplitDialog.DialogCode.Accepted
    dialog.deleteLater()


def test_scan_without_filings_asks_for_them_before_running_anything(scan_dialog, monkeypatch):
    told = []
    monkeypatch.setattr(ui_batch.QMessageBox, "information", lambda *args: told.append(args[2]))
    for row in reversed(range(scan_dialog.files.count())):
        if scan_dialog.files.item(row).data(ui_batch.Qt.ItemDataRole.UserRole).endswith(".01"):
            scan_dialog.files.takeItem(row)
    scan_dialog.start()
    assert scan_dialog.launched == [] and "신고 파일(.01)" in told[0]
