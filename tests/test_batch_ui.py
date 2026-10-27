import json

import pytest
from PySide6.QtWidgets import QApplication

from submit_ui import batch as ui_batch
from submit_ui.qt_app import configure_application
from submit_ui.batch import BatchDialog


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
