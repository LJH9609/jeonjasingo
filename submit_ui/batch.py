"""일괄 신고 창: 홈택스(.01)·위택스(.Y13) 신고 파일 여러 개를 한 번에 신고하고 접수증·납부서를 받는다.

순서는 `hometax.batch`가 정한다(위택스 제출 → 홈택스 신고 → 위택스 납부서, 2026-10-23 사용자 지시).
이 창은 그 명령을 별도 프로세스로 돌리고 결과만 읽는다.

신고서와 첨부서류를 함께 찍은 스캔 PDF를 넣으면, 진행할 때 먼저 `hometax.split`으로 사람별로 나누는 안을 만들어
보여 준다. 승인받은 쪽 범위로 「이름님_신고서.pdf」·「이름님_첨부서류.pdf」를 쓰고, 스캔 대신 첨부서류를 목록에 넣은
뒤 일괄 신고를 시작한다. 검증(제출 안 함)에서는 나누는 안만 보이고 쓰지 않는다.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from hometax.batch import classify
from hometax.split import check_spec, parse_spec

from .hometax import ROOT, parse_result, python_command


def dropped_paths(event) -> list[Path]:
    return [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]


def accept_file_drag(event):
    if dropped_paths(event):
        event.acceptProposedAction()

STATUS = {"saved": "완료", "submitted": "제출됨·납부서 미수령", "unknown": "결과 확인 필요", "failed": "실패",
          "pending": "진행 안 됨", "checked": "검증 통과(제출 안 함)",
          "warning": "경고 확인 필요(제출 안 함)", "incomplete": "접수됨·후속 확인 필요"}
MIXED = ("스캔과 첨부서류 PDF를 함께 넣지 않습니다. 스캔에 모든 사람의 첨부서류가 있으면 스캔만, "
         "아니면 나눈 첨부서류 PDF만 넣으세요.")


def site_of(path: Path) -> str:
    """wetax·hometax·attach·scan. 구분하지 못하면 빈 문자열."""
    try:
        return classify(path).site
    except (ValueError, OSError):
        return ""


class SplitDialog(QDialog):
    """나누는 안을 보이고 쪽 범위를 승인받는다. 확인 필요가 있으면 직접 확인했다고 표시해야 진행할 수 있다."""

    def __init__(self, result: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("스캔 나누기 확인")
        self.setMinimumWidth(720)
        self.pages = int(result.get("pages") or 0)
        self.names = list(result.get("names") or [])
        layout = QVBoxLayout(self)
        intro = QLabel("스캔을 아래처럼 사람별 신고서·첨부서류로 나눕니다. 이름과 쪽 범위가 맞는지 확인하세요. "
                       "첨부서류는 그 사람의 신고가 접수된 뒤 그 신고에 제출하며, 제출한 첨부서류는 되돌릴 수 없습니다.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        plan = QPlainTextEdit("\n".join(result.get("lines") or []))
        plan.setReadOnly(True)
        plan.setMinimumHeight(220)
        layout.addWidget(plan, 1)
        row = QHBoxLayout()
        row.addWidget(QLabel("쪽 범위"))
        self.spec = QLineEdit(result.get("spec") or "")
        row.addWidget(self.spec, 1)
        layout.addLayout(row)
        hint = QLabel("형식: 이름:신고서 쪽/첨부서류 쪽;… (예: 홍길동:1-3/4-11;김철수:12-13/14-16). 스캔의 모든 쪽을 "
                      "한 번씩 적고, 첨부서류가 없으면 「/」 뒤를 비웁니다. 이름은 넣은 신고 파일의 신고인이어야 합니다.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.problem = QLabel("")
        self.problem.setWordWrap(True)
        self.problem.setStyleSheet("color:#b00020;")
        layout.addWidget(self.problem)
        self.ack: QCheckBox | None = None
        if result.get("flags"):
            self.ack = QCheckBox("「확인 필요」를 스캔에서 직접 확인했고, 위 쪽 범위가 맞습니다.")
            self.ack.setStyleSheet("color:#b00020;")
            self.ack.toggled.connect(self.update_ok)
            layout.addWidget(self.ack)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton("나누고 신고 진행", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("취소", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.spec.textChanged.connect(self.update_ok)
        self.update_ok()

    def update_ok(self, *_):
        self.ok.setEnabled(bool(self.chosen()) and (self.ack is None or self.ack.isChecked()))

    def chosen(self) -> str:
        return self.spec.text().strip()

    def accept(self):
        """쪽 범위를 고쳤다가 틀려도 OCR을 다시 돌리지 않게 여기서 형식·쪽·이름을 먼저 본다(쓸 때도 다시 본다)."""
        try:
            check_spec(parse_spec(self.chosen()), self.pages, self.names)
        except ValueError as exc:
            self.problem.setText(str(exc))
            return
        super().accept()


class BatchDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("일괄 신고 (홈택스·위택스)")
        self.setMinimumWidth(680)
        self.process: QProcess | None = None
        self.output = ""
        self.cancelled = False
        self.stage = "batch"  # split(나누는 안) | apply(나누기) | batch(일괄 신고·검증)
        self.check = False
        self.setAcceptDrops(True)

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

        self.summary = QLabel("홈택스 .01과 위택스 .Y13 파일을 함께 고르거나 이 창에 끌어다 놓을 수 있습니다. "
                              "세목(양도·증여·상속·지방소득세)은 파일 내용으로 구분합니다. 위택스를 먼저 제출하고, "
                              "가상계좌가 찍히는 동안 홈택스를 신고한 뒤 위택스 납부서를 받습니다. "
                              "첨부서류 PDF는 파일 이름에 신고인 성명을 넣어 함께 넣으면(예: 홍길동님_첨부서류.pdf) "
                              "양도소득세·증여세 접수 뒤 제출합니다. 신고서와 첨부서류를 함께 찍은 스캔 PDF를 넣으면 "
                              "사람별로 나누는 안을 먼저 보여 주고, 승인하면 「이름님_신고서.pdf」·「이름님_첨부서류.pdf」로 "
                              "나눠 저장 폴더에 둔 뒤 첨부서류를 냅니다. 검증을 통과하면 확인 없이 실제 제출합니다.")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("일괄 신고 진행")
        self.start_button.setStyleSheet("background:#1f5fa8;color:white;padding:3px 14px;")
        self.cancel_button = QPushButton("취소")
        self.cancel_button.setEnabled(False)
        self.close_button = QPushButton("닫기")
        self.check_button = QPushButton("일괄 검증 (제출 안 함)")
        self.check_button.setToolTip("로그인·파일 올리기·검증·미제출 목록까지만 확인합니다. 제출하지 않습니다. "
                                     "스캔은 나누는 안만 보여 주고 나누지 않습니다.")
        self.start_button.clicked.connect(self.start)
        self.check_button.clicked.connect(lambda: self.start(check=True))
        self.cancel_button.clicked.connect(self.cancel)
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.check_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch()
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(200)
        layout.addWidget(self.log, 1)

    def paths(self) -> list[Path]:
        items = [self.files.item(i) for i in range(self.files.count())]
        return [Path(item.data(Qt.ItemDataRole.UserRole) or item.text()) for item in items]

    def add_paths(self, paths: list[Path]) -> list[str]:
        """파일 내용(서식코드)으로 세목을 구분해 목록에 넣는다. 구분하지 못한 파일은 넣지 않고 사유를 돌려준다.
        신고 순서(위택스 먼저)는 `hometax.batch.plan`이 정하므로 여기서는 넣은 순서대로 둔다.
        스캔은 하나만, 첨부서류 PDF와 섞지 않고 받는다(누구의 첨부서류인지 한 군데서만 정한다)."""
        known = {str(path) for path in self.paths()}
        sites = {site_of(path) for path in self.paths()}
        rejected = []
        for path in paths:
            if path.is_dir():
                rejected.append(f"{path.name}: 폴더는 넣지 않습니다. 신고할 파일만 골라 넣으세요.")
                continue
            if str(path) in known:
                continue
            try:
                kind = classify(path)
            except (ValueError, OSError) as exc:
                rejected.append(str(exc))
                continue
            if kind.site == "scan" and "scan" in sites:
                rejected.append(f"{path.name}: 스캔 PDF는 한 번에 하나만 넣습니다. 여러 개면 하나로 합쳐 넣으세요.")
                continue
            if {kind.site, *sites} >= {"scan", "attach"}:
                rejected.append(f"{path.name}: {MIXED}")
                continue
            item = QListWidgetItem(f"[{kind.tax}]  {path}")
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            self.files.addItem(item)
            known.add(str(path))
            sites.add(kind.site)
        return rejected

    def add_and_report(self, paths: list[Path]):
        rejected = self.add_paths(paths)
        if rejected:
            QMessageBox.information(self, "일괄 신고", "다음 파일은 넣지 않았습니다.\n\n" + "\n".join(rejected))

    def add_files(self):
        names, _ = QFileDialog.getOpenFileNames(self, "신고 파일 선택", str(Path.home() / "Desktop"),
                                                "신고 파일·첨부서류·스캔 (*.01 *.Y13 *.y13 *.pdf);;모든 파일 (*)")
        self.add_and_report([Path(name) for name in names])

    def dragEnterEvent(self, event):
        if not self.files.isEnabled():  # 진행 중에는 받지 않는다
            return
        accept_file_drag(event)

    def dropEvent(self, event):
        self.add_and_report(dropped_paths(event))
        event.acceptProposedAction()

    def remove_files(self):
        for item in self.files.selectedItems():
            self.files.takeItem(self.files.row(item))

    def browse_out_dir(self):
        name = QFileDialog.getExistingDirectory(self, "저장 폴더 선택", self.out_dir.text() or str(Path.home()))
        if name:
            self.out_dir.setText(name)

    def set_busy(self, busy: bool):
        for widget in (self.start_button, self.check_button, self.add_button, self.remove_button, self.out_dir, self.files, self.close_button):
            widget.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)

    def out_text(self) -> str:
        return self.out_dir.text().strip().strip('"')

    def command(self, check: bool = False) -> list[str]:
        """check=True는 검증만 한다(hometax.batch --check: prepare만 부르고 제출하지 않음). 스캔은 넘기지 않는다."""
        files = [str(path) for path in self.paths() if site_of(path) != "scan"]
        args = python_command() + ["-m", "hometax.batch"]
        if check:
            return args + ["--check"] + files
        args += files
        out = self.out_text()
        if out:
            args += ["--out", out]
        return args

    def split_command(self, scan: Path, chosen: str = "", digest: str = "") -> list[str]:
        """나누는 안(chosen 없음) 또는 승인한 쪽 범위로 나누기. 신고인 성명은 목록의 .01 파일에서 읽는다."""
        args = python_command() + ["-m", "hometax.split", str(scan)]
        args += [str(path) for path in self.paths() if path.suffix.lower() == ".01"]
        out = self.out_text()
        if out:
            args += ["--out", out]
        if chosen:
            args += ["--apply", chosen, "--digest", digest]
        return args

    def start(self, check: bool = False):
        paths = self.paths()
        if not paths:
            QMessageBox.information(self, "일괄 신고", "신고 파일을 추가하세요.")
            return
        missing = [path.name for path in paths if not path.is_file()]
        if missing:
            QMessageBox.warning(self, "일괄 신고", "찾을 수 없는 파일이 있습니다: " + ", ".join(missing))
            return
        out = self.out_text()
        if out:
            try:
                Path(out).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                QMessageBox.warning(self, "일괄 신고", f"저장 폴더를 만들 수 없습니다: {exc}")
                return
        self.check = check
        scans = [path for path in paths if site_of(path) == "scan"]
        if scans and not any(path.suffix.lower() == ".01" for path in paths):
            QMessageBox.information(self, "일괄 신고", "스캔을 나누려면 스캔에 든 사람들의 양도소득세·증여세 신고 파일(.01)을 "
                                                   "함께 넣으세요. 신고인 성명으로 첨부서류의 주인을 정합니다.")
            return
        if scans:
            self.launch("split", self.split_command(scans[0]), f"▶ 스캔 나누는 안 만들기(쓰지 않음): {scans[0].name}")
        else:
            self.run_batch()

    def run_batch(self):
        count = sum(1 for path in self.paths() if site_of(path) != "scan")
        message = f"▶ 일괄 검증 {count}건 (제출하지 않음)" if self.check else f"▶ 일괄 신고 {count}건"
        self.launch("batch", self.command(self.check), message)

    def launch(self, stage: str, command: list[str], message: str):
        process = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        process.setProcessEnvironment(env)
        process.setWorkingDirectory(str(ROOT))
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self.read_output)
        process.finished.connect(self.process_finished)
        process.errorOccurred.connect(self.process_error)
        self.stage = stage
        self.output = ""
        self.cancelled = False
        self.process = process
        self.set_busy(True)
        self.log.appendPlainText(message)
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
            if self.stage == "batch":
                self.log.appendPlainText("■ 취소했습니다. 제출 단계였던 파일은 접수됐을 수 있습니다. "
                                         "홈택스·위택스 신고내역에서 확인하세요. 자동 재제출하지 않습니다.")
            else:
                self.log.appendPlainText("■ 취소했습니다. 스캔 나누기 단계라 제출한 것은 없습니다.")
            return
        try:
            result, error = parse_result(self.output)
        except (ValueError, TypeError):
            result, error = None, "실행 결과를 읽지 못했습니다."
        if self.stage == "split":
            self.split_done(result, error)
        elif self.stage == "apply":
            self.apply_done(result, error)
        else:
            self.batch_done(result, error)

    def split_done(self, result, error: str):
        if not isinstance(result, dict) or not isinstance(result.get("people"), list):
            self.log.appendPlainText(f"✖ 스캔 나누는 안을 만들지 못했습니다: {error or '결과를 읽지 못했습니다.'} "
                                     "제출한 것은 없습니다.")
            return
        if self.check:
            self.log.appendPlainText("■ 검증이라 스캔은 나누지 않았습니다. 「일괄 신고 진행」 때 이 안을 다시 보여 줍니다.")
            self.run_batch()
            return
        chosen = self.confirm_split(result)
        if not chosen:
            self.log.appendPlainText("■ 나누기를 취소했습니다. 파일을 쓰거나 제출한 것은 없습니다.")
            return
        self.launch("apply", self.split_command(Path(result["scan"]), chosen, result["digest"]),
                    f"▶ 스캔 나누기: {chosen}")

    def confirm_split(self, result: dict) -> str:
        """승인한 쪽 범위. 취소하면 빈 문자열."""
        dialog = SplitDialog(result, self)
        return dialog.chosen() if dialog.exec() == QDialog.DialogCode.Accepted else ""

    def apply_done(self, result, error: str):
        if not isinstance(result, dict) or not isinstance(result.get("files"), list):
            self.log.appendPlainText(f"✖ 스캔을 나누지 못했습니다: {error or '결과를 읽지 못했습니다.'} 제출한 것은 없습니다.")
            return
        scan = Path(result["scan"])
        for row in reversed(range(self.files.count())):
            item = self.files.item(row)
            if Path(item.data(Qt.ItemDataRole.UserRole) or item.text()) == scan:
                self.files.takeItem(row)
        attachments = [Path(f["path"]) for f in result["files"] if f.get("kind") == "첨부서류"]
        rejected = self.add_paths(attachments)
        if rejected:
            self.log.appendPlainText("✖ 나눈 첨부서류를 목록에 넣지 못했습니다: " + " / ".join(rejected) + " 제출한 것은 없습니다.")
            return
        self.log.appendPlainText(f"■ 스캔을 나눴습니다. 첨부서류 {len(attachments)}개를 목록에 넣고 신고를 시작합니다.")
        self.run_batch()

    def batch_done(self, result, error: str):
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
