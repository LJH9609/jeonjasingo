import json
import sys

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
from PySide6.QtCore import QEventLoop, QTimer

from submit_ui import hometax as ui_hometax
from submit_ui.qt_app import configure_application
from submit_ui.hometax import HometaxDialog, parse_result


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    configure_application(instance)
    return instance


@pytest.fixture
def dialog(app, tmp_path, monkeypatch):
    filing = tmp_path / "증여_가상_20260914_G101500.01"
    filing.write_text("x", encoding="cp949")
    window = HometaxDialog("증여세")
    window.path.setText(str(filing))
    window.commands = []
    monkeypatch.setattr(window, "run", lambda step, *args: window.commands.append(args))
    monkeypatch.setattr(ui_hometax.QDesktopServices, "openUrl", lambda url: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: pytest.fail("묻지 않아야 함"))
    yield window
    window.deleteLater()


def finish(window, output, code=0):
    window.step = "신고"
    window.output = output
    window.process_finished(code, None)


def test_parse_result_reads_the_last_result_or_error_line():
    assert parse_result('가상갑 …\nRESULT {"receipt_no": "1"}\n') == ({"receipt_no": "1"}, "")
    assert parse_result("ERROR 검증 오류: 형식 1명, 내용 0명\n") == (None, "검증 오류: 형식 1명, 내용 0명")


def test_one_button_runs_everything_in_one_command_without_asking(dialog, tmp_path):
    assert dialog.out_dir.text() == str(ui_hometax.downloads_dir())  # 기본 저장 폴더는 다운로드
    dialog.out_dir.setText(str(tmp_path / "접수증"))
    dialog.start_button.click()
    assert dialog.commands == [("-m", "hometax.conversion", "run", "증여세", dialog.path.text(), str(tmp_path / "접수증"))]
    assert (tmp_path / "접수증").is_dir()


def test_result_lists_the_receipt_and_a_missing_payment_slip(dialog, tmp_path):
    finish(dialog, "RESULT " + json.dumps({
        "receipt_no": "114-2026-2-1", "receipt": str(tmp_path / "가님 신고서 접수증.pdf"),
        "payment_error": "납부서를 받지 못했습니다: 시간 초과"}, ensure_ascii=False))
    assert str(tmp_path / "가님 신고서 접수증.pdf") in dialog.summary.text()  # 저장한 전체 경로를 보여 준다
    assert "납부서를 받지 못했습니다" in dialog.summary.text()


def test_failure_is_logged(dialog):
    finish(dialog, "ERROR 검증 오류: 형식 1명, 내용 0명", code=1)
    assert "검증 오류" in dialog.log.toPlainText()
    assert dialog.start_button.isEnabled() and not dialog.cancel_button.isEnabled()


@pytest.mark.parametrize("output, warned", [("이미 로그인되어 있습니다.\n", False), ("…\nSTEP 제출\n", True)])
def test_cancel_warns_when_the_submit_button_was_already_pressed(dialog, output, warned):
    class Running:
        killed = False

        def state(self):
            return ui_hometax.QProcess.ProcessState.Running

        def kill(self):
            self.killed = True

    dialog.process = Running()
    dialog.set_busy(True)
    assert dialog.cancel_button.isEnabled() and not dialog.start_button.isEnabled()
    dialog.cancel()
    assert dialog.process.killed
    finish(dialog, output, code=1)
    assert "취소했습니다" in dialog.log.toPlainText()
    assert ("접수됐을 수 있습니다" in dialog.log.toPlainText()) is warned


def test_dialog_passes_the_chosen_tax_to_the_command(app, tmp_path, monkeypatch):
    filing = tmp_path / "양도_가상_20260914_C116300.01"
    filing.write_text("x", encoding="cp949")
    window = HometaxDialog("양도소득세")
    window.path.setText(str(filing))
    commands = []
    monkeypatch.setattr(window, "run", lambda step, *args: commands.append(args))
    window.out_dir.setText(str(tmp_path))
    window.start_button.click()
    assert commands == [("-m", "hometax.conversion", "run", "양도소득세", str(filing), str(tmp_path))]
    assert "양도소득세" in window.windowTitle()
    window.deleteLater()


def test_choosing_a_tax_opens_one_dialog_per_tax(app, monkeypatch):
    owner = QWidget()
    monkeypatch.setattr(ui_hometax, "choose_tax", lambda parent: "상속세")
    first = ui_hometax.open_hometax_dialog(owner)
    assert first.tax == "상속세" and ui_hometax.open_hometax_dialog(owner) is first
    monkeypatch.setattr(ui_hometax, "choose_tax", lambda parent: "")
    assert ui_hometax.open_hometax_dialog(owner) is None
    first.close()
    owner.deleteLater()


def test_process_completion_updates_receipt_summary_without_colliding_with_dialog_signal(app, tmp_path, monkeypatch):
    window = HometaxDialog("증여세")
    monkeypatch.setattr(ui_hometax, "python_command", lambda: [sys.executable, "-u"])
    monkeypatch.setattr(ui_hometax.QDesktopServices, "openUrl", lambda url: None)
    result = {"receipt_no": "synthetic-1", "receipt": str(tmp_path / "가상 접수증.pdf")}
    code = "import sys; sys.stdin.read(); print(" + repr("RESULT " + json.dumps(result)) + ", file=sys.stderr)"
    window.run("신고", "-c", code)
    loop = QEventLoop()
    window.process.finished.connect(loop.quit)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(8000)
    loop.exec()
    if window.process.state() != ui_hometax.QProcess.ProcessState.NotRunning:
        window.process.kill()
        window.process.waitForFinished(3000)
        pytest.fail("대역 프로세스가 표준입력 종료를 받지 못했습니다.")
    assert "접수 완료" in window.summary.text()
    assert "synthetic-1" in window.summary.text()
    assert window.start_button.isEnabled()
    window.close()


def test_malformed_or_incomplete_result_is_not_reported_as_success(dialog):
    finish(dialog, "RESULT {broken-json}")
    assert "실행 결과를 읽지 못했습니다" in dialog.log.toPlainText()
    finish(dialog, 'RESULT {"rows":[]}')
    assert "접수번호·접수증 경로를 확인하지 못했습니다" in dialog.log.toPlainText()
    assert "✔" not in dialog.log.toPlainText()


def test_failed_process_start_restores_buttons_and_reports_failure(app, tmp_path, monkeypatch):
    window = HometaxDialog("증여세")
    monkeypatch.setattr(ui_hometax, "python_command", lambda: [str(tmp_path / "missing-python.exe")])
    window.run("신고", "-c", "pass")
    loop = QEventLoop()
    window.process.errorOccurred.connect(loop.quit)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(5000)
    loop.exec()
    assert window.start_button.isEnabled()
    assert "시작하지 못했습니다" in window.log.toPlainText()
    assert "✔" not in window.log.toPlainText()
    window.close()
