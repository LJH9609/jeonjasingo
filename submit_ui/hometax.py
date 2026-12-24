"""홈택스 신고 창(양도소득세·증여세·상속세): 「신고 진행」 한 번으로 로그인·검증·(사용자가 직접 제출)·접수증·파일명 변경까지
(결정 0011, 2026-12-11 「제출」은 사용자가 Chrome에서 직접 누른다).

브라우저 조작은 `hometax` 패키지가 맡고, 이 창은 그 명령을 별도 프로세스로 돌려 결과만 읽는다.
그 명령은 이 창과 같은 전용 환경(`.venv`, runtime_env)의 Python으로 돌린다(2026-12-23, 기본 파이썬은 쓰지 않는다).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QPushButton, QVBoxLayout,
)

import runtime_env
from hometax import credentials as hometax_credentials
from hometax.batch import late_filing_reason

from . import stopping, vault_ui

ROOT = Path(__file__).resolve().parents[1]


def downloads_dir() -> Path:
    """접수증·납부서 기본 저장 폴더: Windows 「다운로드」(옮겨 두었으면 그 위치). 못 찾으면 홈 폴더 아래 Downloads."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            value, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
        return Path(os.path.expandvars(value))
    except (OSError, ImportError):
        return Path.home() / "Downloads"


def python_command() -> list[str]:
    """브라우저 조작용 전용 환경(.venv)의 Python 실행 파일(runtime_env). -u는 기록을 바로 보이게 한다.
    환경이 없거나 패키지·판이 맞지 않으면 runtime_env.EnvError를 낸다(기본 파이썬으로 넘어가지 않는다)."""
    return [runtime_env.browser_python(), "-u"]


def environment_ready(parent, title: str) -> bool:
    """신고를 시작하기 전에 부른다. 전용 환경이 맞지 않으면 무엇을 실행할지 알리고 False."""
    try:
        python_command()
    except runtime_env.EnvError as exc:
        QMessageBox.warning(parent, title, str(exc))
        return False
    return True


def parse_result(output: str) -> tuple[dict | None, str]:
    """명령 출력에서 마지막 `RESULT {json}` 또는 `ERROR 사유`를 꺼낸다."""
    result, error = None, ""
    for line in output.splitlines():
        if line.startswith("RESULT "):
            result = json.loads(line[7:])
        elif line.startswith("ERROR "):
            error = line[6:]
    return result, error


class HometaxDialog(QDialog):
    """「신고 진행」 하나로 로그인·업로드·검증·제출·접수증 저장까지 한다."""

    def __init__(self, tax: str = "증여세", parent=None):
        super().__init__(parent)
        self.tax = tax
        self.setWindowTitle(f"홈택스 신고 ({tax} 파일변환)")
        self.setMinimumWidth(620)
        self.rows: list[dict] = []
        self.process: QProcess | None = None
        self.step = ""
        self.output = ""
        self.cancelled = False
        self.vault_service = "hometax"

        layout = QVBoxLayout(self)
        pick = QHBoxLayout()
        self.path = QLineEdit()
        self.path.setPlaceholderText("신고 파일(.01)")
        browse = QPushButton("찾아보기")
        browse.clicked.connect(self.browse)
        pick.addWidget(self.path, 1)
        pick.addWidget(browse)
        layout.addLayout(pick)
        out_row = QHBoxLayout()
        out_row.addWidget(QLabel("저장 폴더"))
        self.out_dir = QLineEdit(str(downloads_dir()))
        self.out_dir.setPlaceholderText("접수증·납부서를 저장할 폴더")
        out_browse = QPushButton("폴더 선택")
        out_browse.clicked.connect(self.browse_out_dir)
        out_row.addWidget(self.out_dir, 1)
        out_row.addWidget(out_browse)
        layout.addLayout(out_row)

        vault_row = QHBoxLayout()
        self.vault_status_label = QLabel()
        self.vault_status_label.setWordWrap(True)
        self.login_settings_button = QPushButton("홈택스 로그인 설정")
        self.login_settings_button.clicked.connect(self.configure_hometax_login)
        vault_row.addWidget(self.vault_status_label, 1)
        vault_row.addWidget(self.login_settings_button)
        layout.addLayout(vault_row)

        self.summary = QLabel("신고 파일을 고르고 「신고 진행」을 누르세요. 로그인부터 접수증·납부서 저장과 "
                              "파일명 변경까지 진행합니다. 검증 뒤 제출 목록에서 멈추면 Chrome 화면에서 「전자파일 제출하기」를 "
                              "직접 누르세요. 접수되면 이어서 접수증·납부서를 위 저장 폴더에 둡니다.")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("신고 진행")
        self.start_button.setStyleSheet("background:#1f5fa8;color:white;padding:3px 14px;")
        self.cancel_button = QPushButton("취소")
        self.cancel_button.setEnabled(False)
        self.close_button = QPushButton("닫기")
        self.start_button.clicked.connect(self.start)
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

    def refresh_vault_status(self) -> vault_ui.VaultUiStatus:
        """복호화 없이 현재 공통 로그인 금고의 등록·잠금 상태를 화면에 표시한다."""
        status = vault_ui.inspect_status(self.vault_service)
        self.vault_status_label.setText(status.text)
        self.vault_status_label.setStyleSheet(status.style)
        return status

    def configure_hometax_login(self) -> bool:
        """공통 로그인 금고의 별도 프로세스 카드 창(`card hometax`)을 열어 로그인 정보를 설정한다."""
        if not vault_ui.is_vault_available():
            QMessageBox.information(
                self,
                "홈택스 로그인 설정",
                "로그인 금고가 이 PC에 없거나 비활성화되어 있습니다.\n"
                "도구연결 「받기·올리기」로 로그인 금고를 받아 주세요.",
            )
            return False
        try:
            changed, message = vault_ui.open_card("hometax", sync_hometax_compat=True)
        except Exception as exc:
            QMessageBox.warning(
                self,
                "홈택스 로그인 설정",
                hometax_credentials.mask_text(str(exc)),
            )
            return False
        self.refresh_vault_status()
        if changed and message:
            self.log.appendPlainText(f"■ {message}")
        return changed

    def filing(self) -> Path | None:
        text = self.path.text().strip().strip('"')
        return Path(text) if text and Path(text).is_file() else None

    def browse(self):
        start = str(Path.home() / "Desktop")
        name, _ = QFileDialog.getOpenFileName(self, "신고 파일 선택", start, "신고 파일 (*.01 *.03);;모든 파일 (*)")
        if name:
            self.path.setText(name)

    def output_dir(self) -> Path:
        text = self.out_dir.text().strip().strip('"')
        return Path(text) if text else downloads_dir()

    def browse_out_dir(self):
        name = QFileDialog.getExistingDirectory(self, "저장 폴더 선택", str(self.output_dir()))
        if name:
            self.out_dir.setText(name)

    def set_busy(self, busy: bool):
        self.start_button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self.path.setEnabled(not busy)
        self.out_dir.setEnabled(not busy)
        self.login_settings_button.setEnabled(not busy)

    def run(self, step: str, *args: str):
        if not environment_ready(self, self.windowTitle()):
            return
        command = python_command() + list(args)
        self.step = step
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
        stopping.reset_compare_alert(self)  # 앞 신고의 대조 경고를 새 신고에 남기지 않는다
        self.cancelled = False
        self.process = process
        self.set_busy(True)
        process.start(command[0], command[1:])
        process.closeWriteChannel()

    def read_output(self):
        text = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
        self.output += text
        shown = "\n".join(line for line in text.splitlines() if not line.startswith("RESULT "))
        if shown.strip():
            self.log.appendPlainText(shown.rstrip())
        stopping.show_compare_alerts(self)

    def process_finished(self, code, _status):
        self.set_busy(False)
        stopping.clear_compare_alert(self)
        self.refresh_vault_status()
        if self.cancelled:
            try:
                _, reason = parse_result(self.output)
            except (ValueError, TypeError):
                reason = ""
            if reason:  # 「제출 대기」를 정상 종료 길로 멈췄다: 되돌렸는지(다시 진행 가능) 확인 필요인지 사유가 있다
                self.log.appendPlainText(f"■ {reason}")
                return
            submitted = "STEP 제출" in self.output  # 「STEP 제출 대기」도 포함: 사용자가 이미 눌렀을 수 있다
            self.log.appendPlainText("■ 취소했습니다." + (
                " 제출 단계였으므로 접수됐을 수 있습니다. 홈택스 신고내역 조회에서 확인하세요." if submitted else ""))
            return
        try:
            result, error = parse_result(self.output)
        except (ValueError, TypeError):
            result, error = None, "실행 결과를 읽지 못했습니다. 홈택스 신고내역에서 접수 여부를 확인하세요."
        if code or error or result is None:
            self.log.appendPlainText(f"✖ {self.step} 실패" + (f": {error}" if error else ""))
            if stopping.needs_check(self.output) and self.filing() is not None:
                answer = stopping.ask_release(self, "홈택스 신고", "홈택스",
                                              python_command() + ["-m", "hometax.conversion", "release",
                                                                  str(self.filing())])
                if answer:
                    self.log.appendPlainText(f"■ {answer}")
            number = re.search(r"접수번호: (\S+)", self.output)
            if number:
                self.log.appendPlainText(f"■ 신고는 접수됐습니다(접수번호 {number[1]}). 접수증·납부서만 다시 받으려면 "
                                         f"py -m hometax.conversion receipt {number[1]} <저장폴더> {self.tax} 를 실행하세요.")
            return
        if not isinstance(result, dict) or not result.get("receipt_no") or not result.get("receipt"):
            self.log.appendPlainText("✖ 접수번호·접수증 경로를 확인하지 못했습니다. 홈택스 신고내역에서 확인하세요.")
            return
        if result.get("rename_error"):  # 접수는 됐으나 이름 바꾸기가 빠졌다. 완료로 표시하지 않는다
            self.log.appendPlainText(f"■ {self.step}: 접수됨·후속 확인 필요 — {result['rename_error']}")
        else:
            self.log.appendPlainText(f"✔ {self.step} 완료")
        receipt = Path(result["receipt"])
        lines = [f"접수 완료 · 접수번호 {result['receipt_no']}", f"접수증: {receipt}"]
        if "payment" in result:
            lines.append(f"납부서: {result['payment']}")
        if "payment_error" in result:
            lines.append(f"※ {result['payment_error']} 홈택스 신고내역 조회에서 직접 받으세요.")
        if "rename_error" in result:
            lines.append(f"※ 이름을 바꾸지 못했습니다: {result['rename_error']}")
        self.summary.setText("\n".join(lines))
        if receipt.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(receipt.parent)))
        else:
            self.log.appendPlainText("■ 접수증 파일의 저장을 확인하지 못했습니다. 재신고하지 말고 접수증만 다시 받으세요.")

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.set_busy(False)
            self.log.appendPlainText("✖ 신고 실행 도구를 시작하지 못했습니다. Python 실행 환경을 확인하세요.")

    def start(self):
        """로그인 → 업로드·검증 → 제출 목록에서 사용자가 직접 제출하기를 기다림 → 접수증(·납부서) → 파일명 변경."""
        filing = self.filing()
        if filing is None:
            QMessageBox.information(self, "홈택스 신고", "신고 파일을 선택하세요.")
            return
        late = late_filing_reason(filing)  # 기한후신고 파일은 고를 수는 있게 두고 까닭을 알린다
        if late:
            QMessageBox.warning(self, "홈택스 신고", late)
            return
        if not environment_ready(self, "홈택스 신고"):
            return
        out_dir = self.output_dir()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "홈택스 신고", f"저장 폴더를 만들 수 없습니다: {exc}")
            return
        self.run("신고", "-m", "hometax.conversion", "run", self.tax, str(filing), str(out_dir))

    def cancel(self):
        if self.process is None or self.process.state() == QProcess.ProcessState.NotRunning:
            return
        self.cancelled = True
        if stopping.waiting_for_user(getattr(self, "output", "")):  # 정상 종료 길로 멈춰 되돌림이 돌게 한다(바로 끝내면 파일이 막힌다)
            Path(self.cancel_file).touch()
            self.cancel_button.setEnabled(False)
            self.log.appendPlainText("■ 취소 요청을 보냈습니다. 제출 단추를 누르기 전인지 확인하고 멈춥니다.")
            QTimer.singleShot(stopping.GRACE_MS, self.force_stop)
            return
        self.process.kill()

    def force_stop(self):
        if self.process is not None and self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()

    def reject(self):
        if self.process is not None and self.process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, "홈택스 신고", "진행 중입니다. 멈추려면 「취소」를 누르세요.")
            return
        super().reject()


TAXES = ("양도소득세", "증여세", "상속세")


def choose_tax(parent) -> str:
    """세목을 고르게 한다. 취소하면 빈 문자열."""
    box = QMessageBox(parent)
    box.setWindowTitle("홈택스 신고")
    box.setText("신고할 세목을 고르세요.")
    buttons = {box.addButton(tax, QMessageBox.ButtonRole.AcceptRole): tax for tax in TAXES}
    box.addButton("취소", QMessageBox.ButtonRole.RejectRole)
    box.exec()
    return buttons.get(box.clickedButton(), "")


def open_hometax_dialog(window, tax: str = ""):
    tax = tax or choose_tax(window)
    if not tax:
        return None
    dialogs = window.__dict__.setdefault("hometax_dialogs", {})
    dialog = dialogs.get(tax)
    if dialog is None:
        dialog = dialogs[tax] = HometaxDialog(tax, window)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
