"""위택스 양도소득분 Y13 신고 창. Ego Lite의 사용자 로그인 세션을 사용한다."""
from __future__ import annotations

from pathlib import Path
import json
import subprocess

from PySide6.QtCore import QProcess, QProcessEnvironment
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QInputDialog, QLineEdit, QMessageBox, QPushButton

from hometax import credentials as hometax_credentials
from wetax.conversion import configuration, cut_off, work_dir
from wetax.ego import command

from . import stopping, vault_ui
from .hometax import ROOT, HometaxDialog, environment_ready, parse_result, python_command


class WetaxDialog(HometaxDialog):
    def __init__(self, parent=None):
        super().__init__("개인지방소득세 양도소득분", parent)
        self.setWindowTitle("위택스 신고 (양도소득분 예정신고)")
        self.path.setPlaceholderText("위택스 양도소득분 신고 파일(.Y13)")
        # 기존 홈택스 창의 저장 폴더 행은 PDF 자동 저장 지원 전까지 숨긴다.
        out_layout = self.layout().itemAt(1).layout()
        for index in range(out_layout.count()):
            widget = out_layout.itemAt(index).widget()
            if widget:
                widget.hide()
        self.summary.setText("「검증만」은 Ego Lite에서 제출 전까지 확인합니다. "
                             "「신고 진행」은 Chrome에서 로그인 상태 확인·검증 뒤 제출 목록에서 멈춥니다. 「제출」은 Chrome 화면에서 직접 누르세요. "
                             "결과 화면을 열어 두며 접수증·납부서는 화면에서 받으세요.")
        controls = QHBoxLayout()
        self.login_button = QPushButton("Chrome 위택스 로그인 창")
        self.validate_button = QPushButton("검증만 (제출 안 함)")
        self.credentials_button = QPushButton("자동 로그인 설정")
        self.credentials_button.clicked.connect(self.configure_login)
        self.login_button.clicked.connect(lambda: self.launch("open"))
        self.validate_button.clicked.connect(lambda: self.launch("prepare"))
        controls.addWidget(self.login_button)
        controls.addWidget(self.validate_button)
        controls.addWidget(self.credentials_button)
        self.layout().insertLayout(0, controls)
        self.vault_service = "cert"
        self.login_settings_button.hide()
        self.refresh_vault_status()
        self.config: dict | None = None

    def browse(self):
        name, _ = QFileDialog.getOpenFileName(self, "위택스 양도소득분 파일 선택", str(Path.home() / "Desktop"),
                                             "위택스 예정신고 (*.Y13 *.y13)")
        if name:
            self.path.setText(name)

    def set_busy(self, busy: bool):
        super().set_busy(busy)
        self.login_button.setEnabled(not busy)
        self.validate_button.setEnabled(not busy)
        self.credentials_button.setEnabled(not busy)
        self.close_button.setEnabled(not busy)

    def start(self):
        self.launch("run")

    def configure_login(self):
        if vault_ui.is_vault_available():
            try:
                changed, message = vault_ui.open_card("cert")
            except Exception as exc:
                QMessageBox.warning(
                    self,
                    "위택스 자동 로그인",
                    hometax_credentials.mask_text(str(exc)),
                )
                return
            self.refresh_vault_status()
            if changed and message:
                self.log.appendPlainText(f"■ {message}")
            return
        if not environment_ready(self, "위택스 자동 로그인"):
            return
        name, ok = QInputDialog.getText(self, "위택스 자동 로그인", "인증서 이름(여러 인증서가 있으면 구별할 이름을 입력)")
        if not ok:
            return
        password, ok = QInputDialog.getText(self, "위택스 자동 로그인", "공동인증서 비밀번호", QLineEdit.EchoMode.Password)
        if not ok or not password:
            return
        try:
            done = subprocess.run(python_command() + ["-m", "wetax.login", "save-stdin"],
                                  input=json.dumps({"certificate_name": name, "password": password}),
                                  cwd=ROOT, text=True, encoding="utf-8", capture_output=True, timeout=20)
            if done.returncode or '"saved":true' not in done.stdout:
                raise RuntimeError("인증정보를 저장하지 못했습니다. Python 암호화 모듈 설치를 확인하세요.")
        except (OSError, subprocess.SubprocessError, RuntimeError):
            QMessageBox.warning(self, "위택스 자동 로그인", "인증정보를 저장하지 못했습니다. 실행 환경을 확인하세요.")
            return
        finally:
            password = ""
        self.refresh_vault_status()
        QMessageBox.information(self, "위택스 자동 로그인", "현재 Windows 사용자만 읽을 수 있게 암호화해 저장했습니다. 자동 로그인은 Chrome에서만 실행합니다.")

    def launch(self, action: str):
        if self.process is not None and self.process.state() != QProcess.ProcessState.NotRunning:
            return
        try:
            # 사용자가 버튼을 다시 눌러 로그인 완료 후 조작권을 돌려주는 명시적 동작이다.
            config = configuration(action, self.filing(), resume_login=True,
                                   python_executable=python_command()[0])
            args = command(config, work_dir() / "rounds")
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "위택스 신고", str(exc))
            return
        self.config = config
        self.output = ""
        stopping.reset_compare_alert(self)  # 앞 신고의 대조 경고를 새 신고에 남기지 않는다
        self.cancelled = False
        self.step = "로그인" if action == "open" else "검증" if action == "prepare" else "신고"
        process = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        process.setProcessEnvironment(env)
        process.setWorkingDirectory(str(ROOT))
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self.read_output)
        # QDialog.finished 신호와 같은 이름의 메서드는 Qt가 신호로 연결할 수 있다.
        process.finished.connect(self.process_finished)
        process.errorOccurred.connect(self.process_error)
        self.process = process
        self.set_busy(True)
        self.log.appendPlainText(f"▶ 위택스 {self.step}")
        process.start(args[0], args[1:])
        # Ego Lite CLI는 표준입력 종료도 기다린다. GUI의 열린 쓰기 채널이 실행을 막지 않게 한다.
        process.closeWriteChannel()

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.set_busy(False)
            self.log.appendPlainText("✖ Ego Lite를 시작하지 못했습니다. 설치와 연결을 확인하세요.")

    def cancel(self):
        if not self.config or self.process is None or self.process.state() == QProcess.ProcessState.NotRunning:
            return
        try:
            Path(self.config["cancel_file"]).touch(exist_ok=False)
        except OSError as exc:
            self.log.appendPlainText(f"✖ 취소 요청을 기록하지 못했습니다: {exc}")
            return
        self.cancelled = True
        self.cancel_button.setEnabled(False)
        self.log.appendPlainText("■ 취소 요청을 보냈습니다. 진행 중인 화면 대기가 끝나면 멈춥니다. "
                                 "제출 단계였다면 위택스에서 접수 여부를 확인하세요.")

    def process_finished(self, code, _status):
        self.set_busy(False)
        stopping.clear_compare_alert(self)
        self.refresh_vault_status()
        why = cut_off(self.config, self.output) if self.config else ""
        if why:
            self.output += f"\nERROR {why}\n"
        try:
            result, error = parse_result(self.output)
        except (ValueError, TypeError):
            result, error = None, "실행 결과를 읽지 못했습니다. 위택스 화면을 확인하세요."
        if code or error or result is None:
            self.log.appendPlainText(f"✖ 위택스 {self.step} 중단: {error or 'Ego Lite 연결·조작권을 확인하세요.'}")
            if stopping.needs_check(self.output):  # 「제출 대기」 안내 전에 사용자가 냈을 때도 여기로 온다
                self.summary.setText("제출됐을 수 있는 상태로 멈췄습니다. 위택스에서 접수 여부를 확인하세요. 자동 재제출하지 않습니다.")
            elif "STEP 제출" in self.output:
                self.summary.setText("제출을 시작한 뒤 멈췄습니다. 위택스에서 접수 여부를 확인하세요. 자동 재제출하지 않습니다.")
            # 제출 단계에서 멈춘 파일·남은 잠금은 사용자가 위택스에서 확인했다고 고를 때만 푼다(다음 실행 때 막힌 경우)
            if stopping.needs_check(self.output) and not self.cancelled and self.filing() is not None:
                answer = stopping.ask_release(self, "위택스 신고", "위택스",
                                              python_command() + ["-m", "wetax.conversion", "release", str(self.filing())])
                if answer:
                    self.log.appendPlainText(f"■ {answer}")
            return
        status = result.get("status")
        if status == "login_required":
            browser = "Chrome" if self.config and self.config.get("browser") == "chrome" else "Ego Lite"
            self.summary.setText(f"{browser} 위택스 창에서 직접 로그인하세요. 로그인 완료 후 같은 작업을 다시 누르세요.")
        elif status == "validated":
            rows = result.get("rows", [])
            lines = ["서식검증 통과 · 제출하지 않았습니다."]
            for row in rows:
                lines.append(f"{row['name']} · {row['year']}년 · {row['jurisdiction']} · "
                             f"납부예정금액 {row['payable']:,}원 · 납기일 {row['due_date']}")
            self.summary.setText("\n".join(lines))
        elif status in ("submitted", "submission_unknown"):
            self.summary.setText(result["message"] + " 접수증·납부서는 위택스 화면에서 받으세요.")
        else:
            self.summary.setText("위택스 작업 상태를 확인하지 못했습니다. 실제 화면에서 확인하세요.")
        self.log.appendPlainText("■ " + self.summary.text())

    def reject(self):
        if self.process is not None and self.process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, "위택스 신고", "진행 중입니다. 「취소」를 누르고 중단될 때까지 기다려 주세요.")
            return
        super().reject()


def open_wetax_dialog(window):
    dialog = window.__dict__.get("wetax_dialog")
    if dialog is None:
        dialog = window.wetax_dialog = WetaxDialog(window)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
