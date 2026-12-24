import json
import sys
import subprocess

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
from PySide6.QtCore import QEventLoop, QTimer

from wetax.conversion import configuration
from submit_ui import wetax as ui_wetax
from submit_ui.qt_app import configure_application
from submit_ui.wetax import WetaxDialog, open_wetax_dialog


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    configure_application(instance)
    return instance


@pytest.fixture
def window(app):
    widget = WetaxDialog()
    yield widget
    widget.deleteLater()


def test_ui_separates_login_validation_and_automatic_submission(window, monkeypatch):
    calls = []
    monkeypatch.setattr(window, "launch", calls.append)
    window.login_button.click()
    window.validate_button.click()
    window.start_button.click()
    assert calls == ["open", "prepare", "run"]
    assert ".Y13" in window.path.placeholderText()
    assert "위택스" in window.windowTitle()
    assert "직접 누르세요" in window.summary.text()  # 2026-12-11: 「제출」은 사용자가 누른다
    assert window.out_dir.isHidden()


@pytest.mark.parametrize("action", ["prepare", "run"])
def test_national_file_is_rejected_before_starting_browser(window, tmp_path, monkeypatch, action):
    filing = tmp_path / "국세.01"
    filing.write_bytes(b"not-a-local-file")
    window.path.setText(str(filing))
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[2]))
    monkeypatch.setattr(ui_wetax, "command", lambda *args: pytest.fail("브라우저를 시작하면 안 됨"))
    window.launch(action)
    assert ".Y13" in shown[0]
    assert window.process is None


def test_busy_disables_actions_and_finishing_login_requests_user_login(window):
    window.set_busy(True)
    assert not window.login_button.isEnabled() and not window.close_button.isEnabled()
    window.output = 'RESULT {"status":"login_required","space_id":1}'
    window.process_finished(0, None)
    assert "직접 로그인" in window.summary.text()
    assert window.validate_button.isEnabled()


def test_validation_does_not_claim_submission(window):
    window.output = "RESULT " + json.dumps({"status": "validated", "rows": [{
        "name": "가상인", "year": "2026", "jurisdiction": "가상시", "due_date": "2026-11-30", "payable": 1000,
    }]}, ensure_ascii=False)
    window.process_finished(0, None)
    assert "제출하지 않았습니다" in window.summary.text()
    assert "1,000" in window.summary.text()
    assert "접수 완료" not in window.summary.text()


def test_failure_after_submission_is_not_shown_as_complete(window):
    window.output = "STEP 제출\nERROR 응답 시간 초과\n"
    window.process_finished(1, None)
    assert "접수 여부" in window.summary.text()
    assert "자동 재제출하지 않습니다" in window.summary.text()
    assert "응답 시간 초과" in window.log.toPlainText()


def test_unknown_submission_result_is_not_shown_as_complete(window):
    window.output = 'RESULT {"status":"submission_unknown","message":"접수 여부 미확인"}'
    window.process_finished(0, None)
    assert "접수 여부 미확인" in window.summary.text()
    assert "완료" not in window.summary.text()


def test_cancel_requests_cooperative_stop_without_killing_browser(window, tmp_path):
    class Running:
        def state(self):
            return ui_wetax.QProcess.ProcessState.Running

        def kill(self):
            pytest.fail("실행 프로세스 강제 종료 대신 취소 표식을 사용해야 함")

    window.process = Running()
    window.config = {"cancel_file": str(tmp_path / "cancel")}
    window.cancel()
    assert (tmp_path / "cancel").exists()
    assert window.cancelled
    window.process = None


def test_reopening_reuses_one_dialog_per_owner(app):
    owner = QWidget()
    dialog = open_wetax_dialog(owner)
    assert open_wetax_dialog(owner) is dialog
    dialog.close()
    owner.deleteLater()


def test_configuration_never_needs_credentials_and_gives_each_run_own_cancel_file(tmp_path):
    first = configuration("open", root=tmp_path)
    second = configuration("open", root=tmp_path)
    assert first["state_file"] == second["state_file"]
    assert first["cancel_file"] != second["cancel_file"]
    assert not any("password" in key or "credential" in key for key in first)


def test_validation_and_execution_use_separate_browsers_and_checkpoints(tmp_path):
    source = tmp_path / "가상.Y13"
    source.write_bytes(b"\r\n".join(prefix.ljust(size, b" ") for prefix, size in (
        (b"01C116300", 161), (b"02C116300", 962), (b"03C116300", 250),
    )) + b"\r\n")
    validation = configuration("prepare", source, root=tmp_path)
    execution = configuration("run", source, root=tmp_path)
    assert validation["browser"] == "ego" and execution["browser"] == "chrome"
    assert validation["state_file"] != execution["state_file"]
    assert configuration("open", root=tmp_path)["browser"] == "chrome"
    with pytest.raises(ValueError, match="검증 전용"):
        configuration("run", source, root=tmp_path, browser="ego")


def test_login_setup_sends_secret_through_stdin_without_putting_it_in_arguments(window, monkeypatch):
    # 금고 미설치·비활성화 환경에서는 기존 QInputDialog + save-stdin 경로로 폴백한다.
    monkeypatch.setenv("JHVAULT_DISABLE", "1")
    secret = "synthetic-secret"
    answers = iter([("가상인증서", True), (secret, True)])
    calls = []
    monkeypatch.setattr(ui_wetax.QInputDialog, "getText", lambda *args: next(answers))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)

    def save(args, **kwargs):
        assert secret not in " ".join(args)
        assert json.loads(kwargs["input"])["password"] == secret
        calls.append(True)
        return subprocess.CompletedProcess(args, 0, 'RESULT {"saved":true}', "")

    monkeypatch.setattr(ui_wetax.subprocess, "run", save)
    window.configure_login()
    assert calls == [True]
    assert secret not in window.log.toPlainText()


def test_real_process_stdin_eof_stderr_result_and_completion_reach_the_gui(window, tmp_path, monkeypatch):
    config = {"state_file": str(tmp_path / "session.json"), "cancel_file": str(tmp_path / "cancel")}
    result = {"status": "validated", "rows": [{"name": "가상인", "year": "2026", "jurisdiction": "가상시",
                                                "due_date": "2026-11-30", "payable": 1000}]}
    code = "import sys; sys.stdin.read(); print(" + repr("RESULT " + json.dumps(result)) + ", file=sys.stderr)"
    monkeypatch.setattr(ui_wetax, "configuration", lambda *args, **kwargs: config)
    monkeypatch.setattr(ui_wetax, "command", lambda *args: [sys.executable, "-c", code])
    window.launch("prepare")
    loop = QEventLoop()
    window.process.finished.connect(loop.quit)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(8000)
    loop.exec()
    if window.process.state() != ui_wetax.QProcess.ProcessState.NotRunning:
        window.process.kill()
        window.process.waitForFinished(3000)
        pytest.fail("표준입력이 끝나지 않아 Ego Lite 대역 프로세스가 멈췄습니다.")
    assert "서식검증 통과" in window.summary.text()
    assert window.start_button.isEnabled()


def test_run_leaves_the_submit_button_to_the_user_unless_auto_submit(tmp_path):
    source = tmp_path / "가상.Y13"
    source.write_bytes(b"\r\n".join(prefix.ljust(size, b" ") for prefix, size in (
        (b"01C116300", 161), (b"02C116300", 962), (b"03C116300", 250),
    )) + b"\r\n")
    assert configuration("run", source, root=tmp_path)["auto_submit"] is False
    assert configuration("run", source, root=tmp_path, auto_submit=True)["auto_submit"] is True


@pytest.mark.parametrize("output", [
    "STEP 서식검증\nERROR 검증 결과를 확인하는 동안 제출이 있었습니다. 제출 단계에서 멈춰 제출 여부를 모릅니다.\n",  # 안내 전에 사용자가 제출
    "STEP 서식검증\n",  # 까닭 없이 끊기고 잠금 파일이 남음
])
def test_needs_check_before_the_submit_step_is_not_shown_as_a_plain_stop(window, tmp_path, output):
    state_file = tmp_path / "session.json"
    (tmp_path / "session.json.lock").write_text("")
    window.config = {"browser": "ego", "state_file": str(state_file)}
    window.output = output
    window.process_finished(1, None)
    assert "접수 여부를 확인" in window.summary.text()
    assert "제출 여부를 모릅니다" in window.log.toPlainText()
