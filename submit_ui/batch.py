"""일괄 신고 창: 홈택스(.01)·위택스(.Y13) 신고 파일 여러 개를 한 번에 신고하고 접수증·납부서를 받는다.

순서는 `hometax.batch`가 정한다(위택스 제출 → 홈택스 신고 → 위택스 납부서, 2026-10-23 사용자 지시).
이 창은 그 명령을 별도 프로세스로 돌리고 결과만 읽는다.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit,
    QPushButton, QVBoxLayout,
)

from .hometax import ROOT, parse_result, python_command

STATUS = {"saved": "완료", "submitted": "제출됨·납부서 미수령", "unknown": "결과 확인 필요", "failed": "실패",
          "pending": "진행 안 됨"}


class BatchDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("일괄 신고 (홈택스·위택스)")
        self.setMinimumWidth(680)
        self.process: QProcess | None = None
        self.output = ""
        self.cancelled = False

        layout = QVBoxLayout(self)
        self.files = QListWidget()
        self.files.setMinimumHeight(110)
        layout.addWidget(self.files)
        pick = QHBoxLayout()
        self.add_button = QPushButton("파일 추가")
        self.remove_button = QPushButton("선택 빼기")
        self.add_button.clicked.connect(self.add_files)
        self.remove_button.clicked.connect(self.remove_files)
        pick.addWidget(self.add_button)
        pick.addWidget(self.remove_button)
        pick.addStretch()
        layout.addLayout(pick)
        out_row = QHBoxLayout()
        out_row.addWidget(QLabel("저장 폴더"))
        self.out_dir = QLineEdit()
        self.out_dir.setPlaceholderText("비우면 각 신고 파일과 같은 폴더")
        out_browse = QPushButton("폴더 선택")
        out_browse.clicked.connect(self.browse_out_dir)
        out_row.addWidget(self.out_dir, 1)
        out_row.addWidget(out_browse)
        layout.addLayout(out_row)

        self.summary = QLabel("홈택스 .01과 위택스 .Y13 파일을 함께 고를 수 있습니다. 위택스를 먼저 제출하고, "
                              "가상계좌가 찍히는 동안 홈택스를 신고한 뒤 위택스 납부서를 받습니다. "
                              "검증을 통과하면 확인 없이 실제 제출합니다.")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("일괄 신고 진행")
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
        self.log.setMinimumHeight(200)
        layout.addWidget(self.log, 1)

    def paths(self) -> list[Path]:
        return [Path(self.files.item(i).text()) for i in range(self.files.count())]

    def add_files(self):
        names, _ = QFileDialog.getOpenFileNames(self, "신고 파일 선택", str(Path.home() / "Desktop"),
                                                "신고 파일 (*.01 *.Y13 *.y13);;모든 파일 (*)")
        known = {str(path) for path in self.paths()}
        for name in names:
            if str(Path(name)) not in known:
                self.files.addItem(str(Path(name)))

    def remove_files(self):
        for item in self.files.selectedItems():
            self.files.takeItem(self.files.row(item))

    def browse_out_dir(self):
        name = QFileDialog.getExistingDirectory(self, "저장 폴더 선택", self.out_dir.text() or str(Path.home()))
        if name:
            self.out_dir.setText(name)

    def set_busy(self, busy: bool):
        for widget in (self.start_button, self.add_button, self.remove_button, self.out_dir, self.files, self.close_button):
            widget.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)

    def command(self) -> list[str]:
        args = python_command() + ["-m", "hometax.batch"] + [str(path) for path in self.paths()]
        out = self.out_dir.text().strip().strip('"')
        if out:
            args += ["--out", out]
        return args

    def start(self):
        paths = self.paths()
        if not paths:
            QMessageBox.information(self, "일괄 신고", "신고 파일을 추가하세요.")
            return
        missing = [path.name for path in paths if not path.is_file()]
        if missing:
            QMessageBox.warning(self, "일괄 신고", "찾을 수 없는 파일이 있습니다: " + ", ".join(missing))
            return
        out = self.out_dir.text().strip().strip('"')
        if out:
            try:
                Path(out).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                QMessageBox.warning(self, "일괄 신고", f"저장 폴더를 만들 수 없습니다: {exc}")
                return
        command = self.command()
        process = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        process.setProcessEnvironment(env)
        process.setWorkingDirectory(str(ROOT))
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self.read_output)
        process.finished.connect(self.process_finished)
        process.errorOccurred.connect(self.process_error)
        self.output = ""
        self.cancelled = False
        self.process = process
        self.set_busy(True)
        self.log.appendPlainText(f"▶ 일괄 신고 {len(paths)}건")
        process.start(command[0], command[1:])
        process.closeWriteChannel()

    def read_output(self):
        text = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
        self.output += text
        shown = "\n".join(line for line in text.splitlines() if not line.startswith("RESULT "))
        if shown.strip():
            self.log.appendPlainText(shown.rstrip())

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.set_busy(False)
            self.log.appendPlainText("✖ 신고 실행 도구를 시작하지 못했습니다. Python 실행 환경을 확인하세요.")

    def process_finished(self, _code, _status):
        self.set_busy(False)
        if self.cancelled:
            self.log.appendPlainText("■ 취소했습니다. 제출 단계였던 파일은 접수됐을 수 있습니다. "
                                     "홈택스·위택스 신고내역에서 확인하세요. 자동 재제출하지 않습니다.")
            return
        try:
            result, error = parse_result(self.output)
        except (ValueError, TypeError):
            result, error = None, "실행 결과를 읽지 못했습니다."
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            self.log.appendPlainText(f"✖ 일괄 신고 중단: {error or '결과를 읽지 못했습니다.'} 신고내역에서 접수 여부를 확인하세요.")
            return
        lines = []
        folders = set()
        for item in result["items"]:
            name = Path(item["path"]).name
            line = f"{STATUS.get(item['status'], item['status'])} · {name}"
            if item.get("message"):
                line += f" — {item['message']}"
            lines.append(line)
            for saved in item.get("files", {}).values():
                if saved and Path(saved).is_file():
                    folders.add(Path(saved).parent)
        self.summary.setText("\n".join(lines))
        self.log.appendPlainText("■ " + "\n■ ".join(lines))
        for folder in sorted(folders)[:1]:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def cancel(self):
        if self.process is None or self.process.state() == QProcess.ProcessState.NotRunning:
            return
        self.cancelled = True
        # 일괄 명령은 신고 단계마다 하위 프로세스를 띄운다. 부모만 끝내면 하위가 계속 제출할 수 있어 트리째 끝낸다.
        pid = self.process.processId()
        if pid:
            import subprocess
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20)
        self.process.kill()

    def reject(self):
        if self.process is not None and self.process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, "일괄 신고", "진행 중입니다. 멈추려면 「취소」를 누르세요.")
            return
        super().reject()


def open_batch_dialog(window):
    dialog = window.__dict__.get("batch_dialog")
    if dialog is None:
        dialog = window.batch_dialog = BatchDialog(window)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
