"""시작 창: 홈택스·위택스·일괄 신고 창을 연다. 실제 브라우저 조작은 각 창이 별도 프로세스로 돌린다."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from .batch import accept_file_drag, dropped_paths, open_batch_dialog
from .engagement import open_engagement_dialog
from .clients import ClientsDialog
from .hometax import open_hometax_dialog
from .wetax import open_wetax_dialog


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("전자신고 (홈택스·위택스)")
        self.setMinimumWidth(360)
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("신고 파일을 홈택스·위택스에 제출하고 접수증·납부서를 받습니다.\n"
                                "신고 파일은 양도석사에서 만듭니다."))
        drop = QLabel("신고 파일(.01·.Y13)과 PDF를 여기에 끌어다 놓으면\n"
                      "신고인 성명으로 사람별 칸에 나눠 일괄 신고 창에 넣습니다.\n"
                      "(바로 제출하지 않습니다. 칸을 확인하고 「일괄 신고 진행」을 누르세요.)")
        drop.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop.setStyleSheet("border:2px dashed #8aa8cc;color:#33557a;padding:14px;")
        layout.addWidget(drop)
        style = "background:#1f5fa8;color:white;padding:8px;font-weight:bold;"
        for text, tip, slot in [
            ("홈택스 신고", "양도소득세·증여세·상속세 신고 파일(.01)을 파일변환신고합니다.", lambda: self.open("hometax")),
            ("위택스 신고", "개인지방소득세 양도소득분 신고 파일(.Y13)을 신고합니다.", lambda: self.open("wetax")),
            ("일괄 신고", "칸마다 한 사람의 신고 파일(.01·.Y13)과 PDF를 넣고 위택스 먼저 순서로 신고합니다.",
             lambda: self.open("batch")),
            ("홈택스 수임 고객 조회 (시범)", "기장대리·신고대리 고객을 임시로 표시합니다.",
             lambda: ClientsDialog(self).exec()),
            ("홈택스 수임동의 신청", "사업자가 아닌 개인 고객의 수임동의 신청서를 입력하고 서류 3개를 첨부합니다.",
             lambda: self.open("engagement")),
        ]:
            button = QPushButton(text)
            button.setStyleSheet(style)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            layout.addWidget(button)

    def open(self, kind: str, tax: str = "", files: list[Path] | None = None):
        """kind: hometax·wetax·batch·engagement(파일을 받지 않는다). files가 있으면 파일 칸을 채워 연다. 세목을 고르지 않으면 None."""
        files = files or []
        if kind == "hometax":
            dialog = open_hometax_dialog(self, tax)
            if dialog is not None and files:
                dialog.path.setText(str(files[0]))
        elif kind == "wetax":
            dialog = open_wetax_dialog(self)
            if files:
                dialog.path.setText(str(files[0]))
        elif kind == "batch":
            dialog = open_batch_dialog(self)
            if files:
                dialog.add_and_report(files)
        elif kind == "engagement":
            dialog = open_engagement_dialog(self)
        else:
            raise ValueError(kind)
        return dialog

    def dragEnterEvent(self, event):
        accept_file_drag(event)

    def dropEvent(self, event):
        """끌어다 놓은 파일은 일괄 신고 창으로 보낸다. 세목은 파일 내용(서식코드)으로, 칸은 신고인 성명으로 정한다."""
        event.acceptProposedAction()
        self.open("batch", files=dropped_paths(event))
