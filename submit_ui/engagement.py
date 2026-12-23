"""홈택스 수임동의 신청 창: 고객 성명·주민등록번호와 서류 3개를 받아 `hometax.engagement`를 별도 프로세스로 돌린다.

등록 요청 단추와 「신청하기」는 사용자가 Chrome에서 직접 누른다. 주민등록번호는 그 프로세스의 표준 입력으로만 넘기고,
명령 인수·기록칸·파일에 남기지 않는다. 접수되거나 창을 닫으면 고객 칸을 모두
비워 앞 고객의 서류가 다음 고객의 신청서에 올라가지 않게 한다.
"""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QPushButton, QVBoxLayout,
)

from hometax import credentials as hometax_credentials
from hometax import engagement

from . import stopping, vault_ui
from .hometax import ROOT, environment_ready, parse_result, python_command

TITLE = "홈택스 수임동의 신청"
INTRO = ("사업자가 아닌 개인 고객의 수임동의를 신청합니다. 로그인·입력·서류 첨부는 프로그램이 하고, 등록 단추와 "
         "「신청하기」는 Chrome에서 직접 누릅니다.")


def waiting_for_user(output: str) -> bool:
    """마지막 단계가 「사용자 대기」인가. 그때의 취소는 누르기 전인지 확인하고 멈추게 한다."""
    steps = [line for line in output.splitlines() if line.startswith("STEP ")]
    return bool(steps) and steps[-1].startswith(engagement.USER_STEP)


class EngagementDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.setMinimumWidth(620)
        self.process: QProcess | None = None
        self.output = ""
        self.cancel_file = ""
        self.cancelled = False
        self.asked_own = False  # 마지막으로 물은 「결과 모름」이 지금 칸에 든 고객의 것인가

        layout = QVBoxLayout(self)
        grid = QGridLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("고객 성명")
        self.rrn = QLineEdit()
        self.rrn.setPlaceholderText("숫자 13자리(저장하지 않습니다)")
        self.rrn.setEchoMode(QLineEdit.EchoMode.Password)
        grid.addWidget(QLabel("고객 성명"), 0, 0)
        grid.addWidget(self.name, 0, 1, 1, 2)
        grid.addWidget(QLabel("주민등록번호"), 1, 0)
        grid.addWidget(self.rrn, 1, 1, 1, 2)
        self.paths: dict[str, QLineEdit] = {}
        self.browse_buttons: list[QPushButton] = []
        for row, slot in enumerate(engagement.SLOTS, start=2):
            field = self.paths[slot] = QLineEdit()
            field.setPlaceholderText("PDF·JPG·PNG")
            browse = QPushButton("찾아보기")
            browse.clicked.connect(lambda _checked=False, slot=slot: self.browse(slot))
            self.browse_buttons.append(browse)
            grid.addWidget(QLabel(slot), row, 0)
            grid.addWidget(field, row, 1)
            grid.addWidget(browse, row, 2)
        self.paths[engagement.AGENT_ID].setText(engagement.remembered_agent_id())
        self.paths[engagement.AGENT_ID].setToolTip("파일 위치만 기억합니다. 파일을 복사해 두지 않습니다.")
        layout.addLayout(grid)

        self.registered = QCheckBox("등록 요청은 이미 마쳤음(신청서 입력·첨부부터 시작)")
        layout.addWidget(self.registered)

        vault_row = QHBoxLayout()
        self.vault_status_label = QLabel()
        self.vault_status_label.setWordWrap(True)
        self.login_settings_button = QPushButton("홈택스 로그인 설정")
        self.login_settings_button.clicked.connect(self.configure_login)
        vault_row.addWidget(self.vault_status_label, 1)
        vault_row.addWidget(self.login_settings_button)
        layout.addLayout(vault_row)

        self.summary = QLabel(INTRO)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("신청 준비 시작")
        self.start_button.setStyleSheet("background:#1f5fa8;color:white;padding:3px 14px;")
        self.cancel_button = QPushButton("취소")
        self.cancel_button.setEnabled(False)
        self.close_button = QPushButton("닫기")
        self.start_button.clicked.connect(lambda: self.start())
        self.cancel_button.clicked.connect(self.cancel)
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch()
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(180)
        layout.addWidget(self.log, 1)
        self.refresh_vault_status()

    def refresh_vault_status(self) -> None:
        status = vault_ui.inspect_status("hometax")
        self.vault_status_label.setText(status.text)
        self.vault_status_label.setStyleSheet(status.style)

    def configure_login(self) -> None:
        if not vault_ui.is_vault_available():
            QMessageBox.information(self, "홈택스 로그인 설정", "로그인 금고가 이 PC에 없거나 비활성화되어 있습니다.\n"
                                    "도구연결 「받기·올리기」로 로그인 금고를 받아 주세요.")
            return
        try:
            changed, message = vault_ui.open_card("hometax", sync_hometax_compat=True)
        except Exception as exc:
            QMessageBox.warning(self, "홈택스 로그인 설정", hometax_credentials.mask_text(str(exc)))
            return
        self.refresh_vault_status()
        if changed and message:
            self.log.appendPlainText(f"■ {message}")

    def browse(self, slot: str) -> None:
        now = self.paths[slot].text().strip()
        start = str(Path(now).parent) if now else str(Path.home() / "Desktop")
        name, _ = QFileDialog.getOpenFileName(self, f"{slot} 선택", start, "서류 (*.pdf *.jpg *.jpeg *.png)")
        if name:
            self.paths[slot].setText(name)

    def files(self) -> dict[str, Path]:
        texts = {slot: field.text().strip().strip('"') for slot, field in self.paths.items()}
        return {slot: Path(text) for slot, text in texts.items() if text}

    def clear_customer(self) -> None:
        """고객 칸을 모두 비운다. 세무대리인 신분증만 남긴다."""
        for field in (self.name, self.rrn, self.paths[engagement.CUSTOMER_ID], self.paths[engagement.CONSENT]):
            field.clear()
        self.registered.setChecked(False)

    def set_busy(self, busy: bool) -> None:
        for widget in (self.start_button, self.name, self.rrn, self.registered, self.login_settings_button,
                       *self.paths.values(), *self.browse_buttons):
            widget.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)

    def start(self, replace: bool = False) -> None:
        """입력을 검사하고(로그인 전) 신청 명령을 돌린다. replace는 사용자가 기존 수임 해지 후 등록을 고른 경우다."""
        files = self.files()
        try:
            name, rrn = engagement.check_person(self.name.text(), self.rrn.text())
            engagement.check_files(files)
        except (ValueError, OSError) as exc:
            QMessageBox.information(self, TITLE, str(exc))
            return
        payload = json.dumps({"name": name, "rrn": rrn, "files": {slot: str(path) for slot, path in files.items()},
                              "registered": self.registered.isChecked(), "replace": replace}, ensure_ascii=False)
        self.run("수임동의 신청", ["run"], payload.encode("utf-8"))

    def run(self, step: str, args: list[str], payload: bytes = b"") -> None:
        if not environment_ready(self, TITLE):
            return
        command = [*python_command(), "-m", "hometax.engagement", *args]
        self.log.appendPlainText(f"▶ {step}")
        process = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        self.cancel_file = stopping.new_cancel_file()
        env.insert(stopping.CANCEL_ENV, self.cancel_file)
        process.setProcessEnvironment(env)
        process.setWorkingDirectory(str(ROOT))
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self.read_output)
        process.finished.connect(self.process_finished)
        process.errorOccurred.connect(self.process_error)
        self.output = ""
        self.cancelled = False
        self.process = process
        self.summary.setText(INTRO)
        self.summary.setStyleSheet("")
        self.set_busy(True)
        process.start(command[0], command[1:])
        process.write(payload)
        process.closeWriteChannel()

    def read_output(self) -> None:
        text = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
        self.output += text
        shown = "\n".join(line for line in text.splitlines() if not line.startswith("RESULT "))
        if shown.strip():
            self.log.appendPlainText(shown.rstrip())
        if waiting_for_user(self.output):
            line = [line for line in self.output.splitlines() if line.startswith(engagement.USER_STEP)][-1]
            self.show_summary("▶ " + line.partition(": ")[2], alert=True)

    def show_summary(self, text: str, alert: bool = False) -> None:
        self.summary.setText(text)
        self.summary.setStyleSheet(stopping.ALERT_STYLE if alert else "")

    def process_error(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self.set_busy(False)
            self.log.appendPlainText("✖ 실행 도구를 시작하지 못했습니다. Python 실행 환경을 확인하세요.")

    def process_finished(self, code, _status) -> None:
        self.set_busy(False)
        self.refresh_vault_status()
        try:
            result, error = parse_result(self.output)
        except (ValueError, TypeError):
            result, error = None, ""
        status = result.get("status") if isinstance(result, dict) else None
        if status is None:
            self.show_stopped(error)
            return
        message, stage = result.get("message", ""), result.get("stage", "")
        if status == "settled":
            if result.get("done") and self.asked_own:
                self.clear_customer()
            self.show_summary(message)
        elif status == engagement.ACCEPTED:
            self.clear_customer()
            self.show_summary(f"접수됨(고객 동의는 미확인). {message}")
        elif status == engagement.REJECTED:
            self.show_summary(f"거절됨({stage}). {message or '홈택스가 사유를 알리지 않았습니다.'}", alert=True)
        elif status == engagement.CHOICE:
            self.show_summary(f"멈춤: 기존 수임이 있습니다. {message}", alert=True)
        else:
            self.show_summary(f"알 수 없음({stage}). {message}", alert=True)
        self.log.appendPlainText(f"■ {self.summary.text()}")
        if status == engagement.CHOICE:
            self.ask_replace(message)
        elif status == engagement.UNKNOWN and result.get("key"):
            self.ask_settle(result)

    def show_stopped(self, error: str) -> None:
        """결과 없이 끝났다. 사용자가 누를 수 있던 때였으면 신청하지 않았다고 말하지 않는다."""
        if not error and waiting_for_user(self.output):
            error = "사용자가 누르는 단계에서 끝나 신청 여부를 모릅니다. " + engagement.CHECK_TEXT
        elif not error:
            error = "취소했습니다." if self.cancelled else "실행 결과를 읽지 못했습니다."
        self.show_summary(f"멈춤: {error}", alert=not self.cancelled)
        self.log.appendPlainText(f"■ {self.summary.text()}")

    def ask_replace(self, message: str) -> None:
        answer = QMessageBox.question(
            self, TITLE, f"{message}\n\n기존 수임을 해지하고 등록하는 신청서로 진행할까요?\n"
            "「예」를 누르면 그 신청서에 입력·첨부까지 하고, 「신청하기」는 직접 누릅니다.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self.start(replace=True)

    def ask_settle(self, result: dict) -> None:
        """「결과 모름」을 홈택스에서 확인한 대로 적게 한다. 고르지 않으면 아무것도 바꾸지 않는다."""
        self.asked_own = bool(result.get("own"))
        which = ("이 수임동의서로 낸 신청" if self.asked_own else
                 "같은 성명의 앞선 신청(지금 고객이 아니라 성명이 같은 다른 고객일 수 있습니다)")
        command = self.choose_settle(
            f"결과를 모르는 신청이 있습니다.\n\n대상: {which}\n단계: {result.get('stage', '')}\n"
            f"시각: {result.get('at') or '모름'}\n\n"
            "홈택스에서 이 신청을 직접 확인한 결과를 고르세요. 확인하지 않았으면 「그대로 두기」를 누르세요.")
        if command:
            self.run("「결과 모름」 정리", [command, result["key"]])

    def settle_box(self, text: str) -> tuple[QMessageBox, dict]:
        """질문 창과 단추별 명령. 기본 단추와 닫기는 「그대로 두기」다."""
        box = QMessageBox(QMessageBox.Icon.Warning, TITLE, text, parent=self)
        keep = box.addButton("그대로 두기", QMessageBox.ButtonRole.RejectRole)
        commands = {box.addButton("접수되지 않은 것을 확인함", QMessageBox.ButtonRole.ActionRole): "release",
                    box.addButton("접수된 것을 확인함", QMessageBox.ButtonRole.ActionRole): "accepted"}
        box.setDefaultButton(keep)
        box.setEscapeButton(keep)
        return box, commands

    def choose_settle(self, text: str) -> str:
        box, commands = self.settle_box(text)
        box.exec()
        return commands.get(box.clickedButton(), "")

    def running(self) -> bool:
        return self.process is not None and self.process.state() != QProcess.ProcessState.NotRunning

    def cancel(self) -> None:
        if not self.running():
            return
        self.cancelled = True
        if waiting_for_user(self.output):  # 누르기 전인지 확인하고 멈추게 한다. 바로 끝내면 「결과 모름」으로 남는다
            Path(self.cancel_file).touch()
            self.cancel_button.setEnabled(False)
            self.log.appendPlainText("■ 취소 요청을 보냈습니다. 단추를 누르기 전인지 확인하고 멈춥니다.")
            process = self.process
            QTimer.singleShot(stopping.GRACE_MS, lambda: self.force_stop(process))
            return
        self.process.kill()

    def force_stop(self, process: QProcess) -> None:
        if process is self.process and self.running():
            process.kill()

    def reject(self) -> None:
        if self.running():
            QMessageBox.information(self, TITLE, "진행 중입니다. 멈추려면 「취소」를 누르세요.")
            return
        self.clear_customer()
        super().reject()


def open_engagement_dialog(window) -> EngagementDialog:
    dialog = window.__dict__.get("engagement_dialog")
    if dialog is None:
        dialog = window.engagement_dialog = EngagementDialog(window)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
