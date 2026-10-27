"""시작 창: 홈택스·위택스·일괄 신고 창을 연다. 실제 브라우저 조작은 각 창이 별도 프로세스로 돌린다."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from .batch import open_batch_dialog
from .hometax import open_hometax_dialog
from .wetax import open_wetax_dialog


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("전자신고 (홈택스·위택스)")
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("신고 파일을 홈택스·위택스에 제출하고 접수증·납부서를 받습니다.\n"
                                "신고 파일은 양도석사에서 만듭니다."))
        style = "background:#1f5fa8;color:white;padding:8px;font-weight:bold;"
        for text, tip, slot in [
            ("홈택스 신고", "양도소득세·증여세·상속세 신고 파일(.01)을 파일변환신고합니다.", lambda: self.open("hometax")),
            ("위택스 신고", "개인지방소득세 양도소득분 신고 파일(.Y13)을 신고합니다.", lambda: self.open("wetax")),
            ("일괄 신고", "홈택스(.01)·위택스(.Y13) 파일 여러 개를 위택스 먼저 순서로 신고합니다.",
             lambda: self.open("batch")),
        ]:
            button = QPushButton(text)
            button.setStyleSheet(style)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            layout.addWidget(button)

    def open(self, kind: str, tax: str = "", files: list[Path] | None = None):
        """kind: hometax·wetax·batch. files가 있으면 파일 칸을 채워 연다. 세목을 고르지 않으면 None."""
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
            known = {str(path) for path in dialog.paths()}
            for path in files:
                if str(path) not in known:
                    known.add(str(path))
                    dialog.files.addItem(str(path))
        else:
            raise ValueError(kind)
        return dialog
