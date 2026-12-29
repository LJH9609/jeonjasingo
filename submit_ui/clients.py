"""조회 창 안에서만 목록을 보관한다. ERP에서 호출했을 때만 선택을 반환한다."""

from PySide6.QtCore import QThread, Qt
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from hometax.clients import TITLES, lookup
from .qt_app import configure_application

COLUMNS = {
    "name": "성명·상호", "number": "사업자등록번호", "sector": "업태",
    "item": "종목", "industry_code": "업종코드", "mandate": "수임상태",
}


class Query(QThread):
    def __init__(self, scope):
        super().__init__()
        self.scope = scope
        self.response = {}

    def run(self):
        self.response = lookup({"operation": "clients", "scope": self.scope})


class ClientsDialog(QDialog):
    def __init__(self, parent=None, *, erp=False):
        super().__init__(parent)
        self.setWindowTitle("홈택스 수임 고객 조회 (시범)")
        self.resize(850, 460)
        self.job = None
        self.rows = []
        self.result_data = {"status": "cancelled"}
        self.erp = erp
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.scope = QComboBox()
        for key, label in TITLES.items():
            self.scope.addItem(label, key)
        self.search = QPushButton("조회")
        bar.addWidget(self.scope, 1)
        bar.addWidget(self.search)
        layout.addLayout(bar)
        layout.addWidget(QLabel("창을 닫으면 목록이 사라집니다. " + (
            "체크한 고객만 사무소 ERP로 전달합니다." if erp else
            "ERP로 전달하려면 사무소 ERP에서 조회 창을 열어야 합니다."
        )))
        self.table = QTableWidget(0, len(COLUMNS) + 1)
        self.table.setHorizontalHeaderLabels(["선택", *COLUMNS.values()])
        self.table.setColumnHidden(0, not erp)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setColumnWidth(0, 54)
        self.table.setColumnWidth(1, 180)
        self.table.setColumnWidth(2, 142)
        layout.addWidget(self.table)
        footer = QHBoxLayout()
        self.status = QLabel()
        footer.addWidget(self.status, 1)
        self.send = QPushButton("선택한 고객을 ERP로 전달")
        self.send.setVisible(erp)
        self.send.setAutoDefault(False)
        footer.addWidget(self.send)
        close = QPushButton("닫기")
        footer.addWidget(close)
        layout.addLayout(footer)
        close.clicked.connect(self.reject)
        self.scope.currentIndexChanged.connect(self.reset)
        self.search.clicked.connect(self.start)
        self.table.itemChanged.connect(self.update_selection)
        self.send.clicked.connect(self.transfer)
        self.reset()

    def reset(self):
        self.rows = []
        self.table.setRowCount(0)
        self.send.setEnabled(False)
        self.status.setText("조회 종류를 고르고 조회를 누르세요.")

    def start(self):
        if self.job:
            return
        self.reset()
        self.scope.setEnabled(False)
        self.search.setEnabled(False)
        self.status.setText("홈택스 로그인 및 조회 중입니다.")
        self.job = Query(self.scope.currentData())
        self.job.finished.connect(self.finish)
        self.job.start()

    def finish(self):
        job, self.job = self.job, None
        self.scope.setEnabled(True)
        self.search.setEnabled(True)
        if job.scope == self.scope.currentData():
            self.display(job.response)
        job.response = {}
        job.deleteLater()

    def display(self, response):
        self.reset()
        if response.get("status") in {"need_login", "auth_blocked"}:
            self.status.setText("로그인 금고에서 홈택스와 인증서 등록·잠금 상태를 확인하세요.")
            return
        if response.get("scope") == self.scope.currentData():
            if response.get("status") == "empty":
                self.status.setText("조회 결과가 없습니다.")
                return
            if response.get("status") == "ok":
                self.rows = response["result"]
        if not self.rows:
            self.status.setText("조회 미확인 · 금고 로그인, 권한 또는 화면 구성을 확인하세요.")
            return
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.rows))
        for i, row in enumerate(self.rows):
            check = QTableWidgetItem()
            check.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(i, 0, check)
            for j, key in enumerate(COLUMNS, 1):
                self.table.setItem(i, j, QTableWidgetItem(row.get(key, "")))
        self.table.blockSignals(False)
        self.update_selection()

    def selected(self):
        return [row for i, row in enumerate(self.rows)
                if self.erp and self.table.item(i, 0).checkState() == Qt.CheckState.Checked]

    def update_selection(self):
        count = len(self.selected())
        self.send.setEnabled(bool(count))
        self.status.setText(f"조회 {len(self.rows)}건" + (f" · 선택 {count}건" if self.erp else ""))

    def transfer(self):
        chosen = self.selected()
        if chosen and not self.job:
            self.result_data = {"status": "selected", "scope": self.scope.currentData(), "result": chosen}
            self.done(QDialog.DialogCode.Accepted)

    def done(self, code):
        if self.job:
            self.status.setText("조회가 끝나면 닫을 수 있습니다.")
            return
        self.reset()
        super().done(code)


def select_clients():
    app = QApplication([])
    configure_application(app)
    dialog = ClientsDialog(erp=True)
    dialog.exec()
    return dialog.result_data
