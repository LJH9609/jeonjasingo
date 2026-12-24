"""일괄 신고 창: 사람의 신고 한 건마다 칸 하나에 신고 파일과 PDF를 넣고, 한꺼번에 신고해 접수증·납부서를 받는다.

순서는 `hometax.batch`가 정한다(위택스 제출 → 홈택스 신고 → 위택스 납부서, 2026-10-23 사용자 지시).
이 창은 그 명령을 별도 프로세스로 돌리고 결과만 읽는다.

칸(2026-10-31 사용자 지시): 처음 하나, 「칸 추가」로 4개까지. 칸 하나에 한 사람의 신고 한 건을 넣는다(홈택스 신고
파일 .01 하나, 있으면 그 신고의 위택스 신고 파일 .Y13과 PDF 하나). 칸의 PDF는 그 칸의 홈택스 신고가 접수된 뒤 그
신고에 낸다(`hometax.batch --attach`). 이름에 「첨부서류」가 있는 PDF는 그대로 내고, 없는 PDF는 신고서와 첨부서류를
함께 찍은 스캔으로 본다. 스캔이 있으면 진행할 때 칸마다 `hometax.split`으로 나누는 안을 만들고, 모든 칸의 안을
승인받은 뒤에야 나눈다. 칸의 스캔을 나눈 첨부서류로 바꾼 뒤 일괄 신고를 시작한다. 검증(제출 안 함)에서는 나누는
안만 보이고 쓰지 않는다. 시작 창·양도석사가 넘긴 파일은 신고인 성명으로 칸을 찾아 넣는다(`place`).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from hometax.batch import ATTACH_TAXES, SCAN, classify, named_other, taxpayer_name
from hometax.split import check_spec, parse_spec

from . import stopping
from .hometax import ROOT, environment_ready, parse_result, python_command

MAX_BOXES = 4
ENTRY = Qt.ItemDataRole.UserRole
ORDER = {"hometax": 0, "wetax": 1, "attach": 2, "scan": 2}  # 칸 안의 차례: .01 → .Y13 → PDF


def dropped_paths(event) -> list[Path]:
    return [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]


def accept_file_drag(event):
    if dropped_paths(event):
        event.acceptProposedAction()

STATUS = {"saved": "완료", "submitted": "제출됨·납부서 미수령", "unknown": "결과 확인 필요", "failed": "실패",
          "pending": "진행 안 됨", "checked": "검증 통과(제출 안 함)",
          "warning": "경고 확인 필요(제출 안 함)", "incomplete": "접수됨·후속 확인 필요"}
INTRO = ("칸마다 한 사람의 신고 한 건을 넣습니다. 같은 사람이 양도소득세와 증여세를 함께 신고하면 칸 두 개를 씁니다. "
         "세목(양도·증여·상속·지방소득세)은 파일 내용으로 구분합니다. 칸의 PDF는 그 칸의 신고가 접수된 뒤 그 신고에 냅니다. "
         "이름에 「첨부서류」가 있는 PDF는 그대로 내고, 없는 PDF는 신고서와 첨부서류를 함께 찍은 스캔으로 보아 나누는 안을 "
         "먼저 보여 줍니다. 승인하면 「이름님_신고서.pdf」·「이름님_첨부서류.pdf」로 나눠 저장 폴더에 두고 첨부서류만 냅니다. "
         "위택스를 먼저 제출하고, 가상계좌가 찍히는 동안 홈택스를 신고한 뒤 위택스 납부서를 받습니다. "
         "검증을 통과하면 제출 목록에서 멈춥니다. Chrome 화면에서 「제출」을 직접 누르면 이어서 접수증·납부서를 받습니다.")


@dataclass(frozen=True)
class Entry:
    """칸에 넣은 파일 하나. site: hometax(.01)·wetax(.Y13)·attach(첨부서류 PDF)·scan(나누기 전 스캔 PDF)."""
    path: Path
    site: str
    tax: str
    owner: str = ""  # 신고인 성명(.01·.Y13에서 읽는다. 못 읽으면 빈 문자열)

    @property
    def pdf(self) -> bool:
        return self.site in ("attach", "scan")


def entry_of(path: Path) -> Entry:
    """파일 내용(서식코드)으로 세목을 구분하고 신고인 성명을 읽는다. 받지 않는 파일은 ValueError·OSError."""
    kind = classify(path)
    owner = ""
    if kind.site in ("hometax", "wetax"):
        try:
            owner = taxpayer_name(path)
        except (ValueError, OSError):  # 상속세 등 성명 위치를 모르는 신고 파일
            owner = ""
    return Entry(path, kind.site, kind.tax, owner)


class SplitDialog(QDialog):
    """칸 하나의 나누는 안을 보이고 쪽 범위를 승인받는다. 확인 필요가 있으면 직접 확인했다고 표시해야 진행할 수 있다."""

    def __init__(self, result: dict, parent=None, label: str = "", last: bool = True):
        super().__init__(parent)
        self.setWindowTitle(f"스캔 나누기 확인 — {label}" if label else "스캔 나누기 확인")
        self.setMinimumWidth(720)
        self.pages = int(result.get("pages") or 0)
        self.names = list(result.get("names") or [])
        layout = QVBoxLayout(self)
        intro = QLabel("스캔을 아래처럼 신고서와 첨부서류로 나눕니다. 쪽 범위가 맞는지 확인하세요. 첨부서류는 이 칸의 신고가 "
                       "접수된 뒤 그 신고에 제출하며, 제출한 첨부서류는 되돌릴 수 없습니다.")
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
        hint = QLabel("형식: 이름:신고서 쪽/첨부서류 쪽 (예: 홍길동:1-3/4-11). 스캔의 모든 쪽을 한 번씩 적습니다. 신고서가 "
                      "없으면 「/」 앞을, 첨부서류가 없으면 「/」 뒤를 비웁니다. 이름은 칸의 신고인입니다.")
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
        self.ok = buttons.addButton("나누고 신고 진행" if last else "승인하고 다음 칸 보기",
                                    QDialogButtonBox.ButtonRole.AcceptRole)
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


class FilingBox(QGroupBox):
    """칸: 한 사람의 신고 한 건. 홈택스 신고 파일(.01) 하나와, 있으면 그 신고의 위택스 신고 파일(.Y13)과 PDF 하나."""

    def __init__(self, dialog: BatchDialog):
        super().__init__(dialog)
        self.dialog = dialog
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        self.hint = QLabel("한 사람의 신고 한 건을 끌어다 놓으세요: 홈택스 신고 파일(.01) 하나, 있으면 위택스 신고 파일(.Y13)과 "
                           "PDF 하나.")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#777;")
        layout.addWidget(self.hint)
        self.files = QListWidget()  # 끌어다 놓기는 칸이 받는다(목록은 받지 않는다)
        self.files.setMinimumHeight(66)
        layout.addWidget(self.files, 1)
        row = QHBoxLayout()
        self.add_button = QPushButton("파일 추가")
        self.remove_button = QPushButton("선택 빼기")
        self.delete_button = QPushButton("칸 삭제")
        self.add_button.clicked.connect(self.pick)
        self.remove_button.clicked.connect(self.remove_selected)
        self.delete_button.clicked.connect(lambda: self.dialog.remove_box(self))
        row.addWidget(self.add_button)
        row.addWidget(self.remove_button)
        row.addStretch()
        row.addWidget(self.delete_button)
        layout.addLayout(row)

    @property
    def number(self) -> int:
        return self.dialog.boxes.index(self) + 1

    def entries(self) -> list[Entry]:
        return [self.files.item(row).data(ENTRY) for row in range(self.files.count())]

    def paths(self) -> list[Path]:
        return [entry.path for entry in self.entries()]

    def find(self, *sites: str) -> Entry | None:
        return next((entry for entry in self.entries() if entry.site in sites), None)

    def filing(self) -> Entry | None:
        """홈택스 신고 파일(.01). 칸의 PDF는 이 신고에 낸다."""
        return self.find("hometax")

    def filings(self) -> list[Path]:
        """신고할 파일(.01·.Y13). 나누기 전 스캔과 첨부서류는 뺀다."""
        return [entry.path for entry in self.entries() if entry.site in ("hometax", "wetax")]

    def owner(self) -> str:
        """칸의 신고인: 홈택스 신고 파일의 성명, 없으면 위택스 신고 파일의 성명."""
        entry = self.find("hometax") or self.find("wetax")
        return entry.owner if entry else ""

    def scan(self) -> Path | None:
        entry = self.find("scan")
        return entry.path if entry else None

    def attachment(self) -> Path | None:
        entry = self.find("attach")
        return entry.path if entry else None

    def refusal(self, entry: Entry) -> str:
        """이 칸에 넣지 못하는 사유. 칸 하나에는 한 사람의 신고 한 건만 둔다."""
        if entry.site == "hometax" and self.find("hometax"):
            return "칸 하나에 홈택스 신고 파일(.01)은 하나입니다. 같은 사람의 다른 세목 신고는 새 칸에 넣으세요."
        if entry.site == "wetax" and self.find("wetax"):
            return "칸 하나에 위택스 신고 파일(.Y13)은 하나입니다."
        if entry.pdf and self.find("attach", "scan"):
            return "칸 하나에 PDF는 하나입니다. 여러 개면 하나로 합쳐 넣으세요."
        return ""

    def add(self, entry: Entry):
        label = {"attach": "첨부서류", "scan": SCAN}.get(entry.site, entry.tax)
        item = QListWidgetItem(f"[{label}]  {entry.path.name}")
        item.setToolTip(str(entry.path))
        item.setData(ENTRY, entry)
        self.files.insertItem(sum(1 for other in self.entries() if ORDER[other.site] <= ORDER[entry.site]), item)
        self.refresh()

    def take(self, path: Path):
        for row in reversed(range(self.files.count())):
            if self.files.item(row).data(ENTRY).path == path:
                self.files.takeItem(row)
        self.refresh()

    def refresh(self):
        entry = self.find("hometax") or self.find("wetax")
        title = f"칸 {self.number}"
        if entry:
            title += f" · {entry.owner or entry.path.name} {entry.tax}"
        self.setTitle(title)
        self.hint.setVisible(self.files.count() == 0)

    def problems(self, others: list[str]) -> list[str]:
        """시작 전에 멈출 사유. others는 다른 칸의 신고인 성명이다(PDF 이름에 다른 사람이 보이는지 본다)."""
        filing, local, pdf = self.find("hometax"), self.find("wetax"), self.find("attach", "scan")
        found = []
        if local and filing:
            if filing.tax != "양도소득세":
                found.append("위택스 신고 파일(지방소득세)은 그 양도소득세 신고 파일과 같은 칸에 넣습니다.")
            elif local.owner != filing.owner:
                found.append(f"위택스 신고 파일의 신고인({local.owner or '못 읽음'})이 홈택스 신고 파일의 "
                             f"신고인({filing.owner or '못 읽음'})과 다릅니다.")
        if not pdf:
            return found
        if not filing:
            found.append("PDF를 낼 홈택스 신고 파일(.01)이 없습니다. 그 신고 파일을 같은 칸에 넣으세요.")
        elif filing.tax not in ATTACH_TAXES:
            found.append(f"{filing.tax}는 첨부서류를 자동으로 내지 않습니다. PDF를 빼세요.")
        elif not filing.owner:
            found.append(f"{filing.path.name}에서 신고인 성명을 읽지 못했습니다.")
        else:
            other = named_other(pdf.path, filing.owner, others)
            if other:
                found.append(f"PDF 이름의 성명({other})이 칸의 신고인({filing.owner})과 다릅니다. 그 사람의 칸으로 옮기세요.")
        return found

    def pick(self):
        names, _ = QFileDialog.getOpenFileNames(self, f"칸 {self.number}에 넣을 파일", str(Path.home() / "Desktop"),
                                                "신고 파일·PDF (*.01 *.03 *.Y13 *.y13 *.pdf);;모든 파일 (*)")
        self.dialog.add_and_report([Path(name) for name in names], self)

    def remove_selected(self):
        for item in self.files.selectedItems():
            self.files.takeItem(self.files.row(item))
        self.refresh()

    def dragEnterEvent(self, event):
        if not self.dialog.busy:  # 진행 중에는 받지 않는다
            accept_file_drag(event)

    def dropEvent(self, event):
        self.dialog.add_and_report(dropped_paths(event), self)
        event.acceptProposedAction()


class BatchDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("일괄 신고 (홈택스·위택스)")
        self.setMinimumWidth(820)
        self.process: QProcess | None = None
        self.output = ""
        self.cancelled = False
        self.busy = False
        self.stage = "batch"  # split(나누는 안) | apply(나누기) | batch(일괄 신고·검증)
        self.check = False
        self.current: FilingBox | None = None  # 지금 안을 만들거나 나누는 칸
        self.waiting: list[FilingBox] = []  # 아직 안을 만들지 않은 스캔 칸
        self.plans: list[tuple[FilingBox, dict]] = []  # 만든 나누는 안(모두 만든 뒤 칸마다 승인받는다)
        self.approved: list[tuple[FilingBox, dict, str]] = []  # 승인했고 아직 나누지 않은 쪽 범위
        self.setAcceptDrops(True)

        layout = QVBoxLayout(self)
        self.grid = QGridLayout()
        layout.addLayout(self.grid)
        self.boxes: list[FilingBox] = []
        box_row = QHBoxLayout()
        self.add_box_button = QPushButton("칸 추가")
        self.add_box_button.clicked.connect(self.add_box)
        box_row.addWidget(self.add_box_button)
        box_row.addWidget(QLabel(f"칸 하나에 한 사람의 신고 한 건을 넣습니다(칸은 {MAX_BOXES}개까지)."))
        box_row.addStretch()
        layout.addLayout(box_row)
        self.add_box()

        out_row = QHBoxLayout()
        out_row.addWidget(QLabel("저장 폴더"))
        self.out_dir = QLineEdit()
        self.out_dir.setPlaceholderText("비우면 각 신고 파일과 같은 폴더. 스캔을 넣으면 꼭 정합니다(예: 사건 폴더의 OUT\\00. 최종본)")
        self.out_browse = QPushButton("폴더 선택")
        self.out_browse.clicked.connect(self.browse_out_dir)
        out_row.addWidget(self.out_dir, 1)
        out_row.addWidget(self.out_browse)
        layout.addLayout(out_row)

        self.summary = QLabel(INTRO)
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
        self.log.setAcceptDrops(False)  # 기록 위에 놓은 파일도 창이 받아 칸에 나눈다
        self.log.setMinimumHeight(180)
        layout.addWidget(self.log, 1)

    # ---------- 칸 ----------

    def add_box(self) -> FilingBox | None:
        if len(self.boxes) >= MAX_BOXES:
            return None
        box = FilingBox(self)
        self.boxes.append(box)
        self.arrange()
        return box

    def remove_box(self, box: FilingBox):
        if self.busy or len(self.boxes) <= 1 or box not in self.boxes:
            return
        self.boxes.remove(box)
        self.grid.removeWidget(box)
        box.setParent(None)
        box.deleteLater()
        self.arrange()

    def arrange(self):
        """칸을 두 개씩 한 줄에 놓고 번호를 다시 매긴다."""
        for box in self.boxes:
            self.grid.removeWidget(box)
        for index, box in enumerate(self.boxes):
            self.grid.addWidget(box, index // 2, index % 2)
            box.refresh()
        self.update_buttons()

    def update_buttons(self):
        self.add_box_button.setEnabled(not self.busy and len(self.boxes) < MAX_BOXES)
        for box in self.boxes:
            box.delete_button.setEnabled(not self.busy and len(self.boxes) > 1)

    def paths(self) -> list[Path]:
        return [path for box in self.boxes for path in box.paths()]

    def box_of(self, path: Path) -> FilingBox | None:
        return next((box for box in self.boxes if path in box.paths()), None)

    def add_paths(self, paths: list[Path], box: FilingBox | None = None) -> list[str]:
        """파일을 칸에 넣는다. box를 주면 그 칸에, 주지 않으면(시작 창·양도석사·창 바깥에 놓은 파일) 신고인 성명으로
        칸을 찾는다(`place`). 넣지 않은 파일은 사유를 돌려준다. 신고 순서(위택스 먼저)는 `hometax.batch.plan`이 정한다."""
        if self.busy:
            return [f"{path.name}: 일괄 신고가 진행 중이라 넣지 않았습니다. 끝난 뒤 다시 넣으세요." for path in paths]
        rejected, entries, seen = [], [], set()
        for path in paths:
            if path.is_dir():
                rejected.append(f"{path.name}: 폴더는 넣지 않습니다. 신고할 파일만 골라 넣으세요.")
                continue
            where = self.box_of(path)
            if where is not None or path in seen:
                if where is not None and box is not None and where is not box:
                    rejected.append(f"{path.name}: 이미 칸 {where.number}에 있습니다.")
                continue
            seen.add(path)
            try:
                entries.append(entry_of(path))
            except (ValueError, OSError) as exc:
                rejected.append(str(exc))
        if box is None:  # .01이 먼저 칸을 잡아야 .Y13·PDF가 같은 사람의 칸을 찾는다
            entries.sort(key=lambda entry: ORDER[entry.site])
        for entry in entries:
            target, problem = (box, box.refusal(entry)) if box is not None else self.place(entry)
            if problem:
                rejected.append(f"{entry.path.name}: {problem}")
            else:
                target.add(entry)
        return rejected

    def place(self, entry: Entry) -> tuple[FilingBox | None, str]:
        """칸을 고르지 않고 넘긴 파일의 칸. .Y13은 같은 신고인의 양도소득세 칸에, PDF는 이름에 신고인 성명이 든 칸(파일이
        든 칸이 하나뿐이면 그 칸)에 넣는다. 그 밖에는 빈 칸, 없으면 새 칸이다. 정하지 못하면 (None, 사유)."""
        if entry.pdf:
            fits = [box for box in self.boxes if box.owner() and not box.find("attach", "scan")
                    and box.owner() in entry.path.stem and not named_other(entry.path, box.owner())]
            filled = [box for box in self.boxes if box.entries()]
            if not fits and len(filled) == 1 and not filled[0].find("attach", "scan") \
                    and not named_other(entry.path, filled[0].owner()):
                fits = filled
            if len(fits) == 1:
                return fits[0], ""
            return None, "어느 칸의 PDF인지 정하지 못했습니다. 그 사람의 칸에 끌어다 놓으세요."
        if entry.owner and entry.site == "wetax":  # 지방소득세 양도소득분은 그 양도소득세 신고와 한 칸이다
            fits = [box for box in self.boxes if box.filing() and box.filing().tax == "양도소득세"
                    and box.filing().owner == entry.owner and not box.find("wetax")]
            if len(fits) == 1:
                return fits[0], ""
        if entry.owner and entry.tax == "양도소득세":  # 먼저 넣은 같은 사람의 .Y13만 있는 칸
            fits = [box for box in self.boxes if not box.filing() and box.find("wetax")
                    and box.find("wetax").owner == entry.owner]
            if len(fits) == 1:
                return fits[0], ""
        empty = next((box for box in self.boxes if not box.entries()), None) or self.add_box()
        if empty is None:
            return None, f"칸은 {MAX_BOXES}개까지입니다. 이번 일괄 신고를 마친 뒤 넣으세요."
        return empty, ""

    def add_and_report(self, paths: list[Path], box: FilingBox | None = None):
        rejected = self.add_paths(paths, box)
        if rejected:
            QMessageBox.information(self, "일괄 신고", "다음 파일은 넣지 않았습니다.\n\n" + "\n".join(rejected))

    def dragEnterEvent(self, event):
        if not self.busy:  # 진행 중에는 받지 않는다
            accept_file_drag(event)

    def dropEvent(self, event):
        self.add_and_report(dropped_paths(event))
        event.acceptProposedAction()

    def browse_out_dir(self):
        name = QFileDialog.getExistingDirectory(self, "저장 폴더 선택", self.out_dir.text() or str(Path.home()))
        if name:
            self.out_dir.setText(name)

    def set_busy(self, busy: bool):
        self.busy = busy
        for widget in (*self.boxes, self.start_button, self.check_button, self.out_dir, self.out_browse, self.close_button):
            widget.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self.update_buttons()

    def out_text(self) -> str:
        return self.out_dir.text().strip().strip('"')

    # ---------- 진행 ----------

    def problems(self, check: bool) -> list[str]:
        """시작 전에 멈출 사유: 칸마다 한 사람의 신고 한 건인지, PDF를 낼 신고가 있는지, 스캔을 나눌 저장 폴더가 있는지."""
        filled = [box for box in self.boxes if box.entries()]
        if not filled:
            return ["칸에 신고 파일을 넣으세요."]
        missing = [path.name for path in self.paths() if not path.is_file()]
        if missing:
            return ["찾을 수 없는 파일이 있습니다: " + ", ".join(missing)]
        found = []
        for box in filled:
            others = [other.owner() for other in filled if other is not box]
            found += [f"칸 {box.number}: {problem}" for problem in box.problems(others)]
        if not check and not self.out_text() and any(box.scan() for box in filled):
            found.append("스캔을 나누려면 저장 폴더를 정하세요(예: 사건 폴더의 OUT\\00. 최종본). 나눈 신고서·첨부서류와 "
                         "접수증·납부서를 그 폴더에 둡니다.")
        return found

    def command(self, check: bool = False) -> list[str]:
        """칸 순서대로 신고 파일을 넘기고, 칸의 첨부서류는 `--attach <신고 파일> <첨부서류>`로 짝지어 넘긴다. 나누기 전
        스캔은 넘기지 않는다. check=True는 검증만 한다(hometax.batch --check, 제출하지 않으므로 저장 폴더도 넘기지 않는다)."""
        args = python_command() + ["-m", "hometax.batch"] + (["--check"] if check else [])
        args += [str(path) for box in self.boxes for path in box.filings()]
        for box in self.boxes:
            filing, attachment = box.filing(), box.attachment()
            if filing and attachment:
                args += ["--attach", str(filing.path), str(attachment)]
        out = self.out_text()
        if out and not check:
            args += ["--out", out]
        return args

    def split_command(self, box: FilingBox, chosen: str = "", digest: str = "") -> list[str]:
        """칸의 스캔과 홈택스 신고 파일로 나누는 안(chosen 없음)을 만들거나, 승인한 쪽 범위로 나눈다."""
        args = python_command() + ["-m", "hometax.split", str(box.scan()), str(box.filing().path)]
        out = self.out_text()
        if out:
            args += ["--out", out]
        if chosen:
            args += ["--apply", chosen, "--digest", digest]
        return args

    def start(self, check: bool = False):
        problems = self.problems(check)
        if problems:
            QMessageBox.warning(self, "일괄 신고", "시작하지 않았습니다. 고친 뒤 다시 누르세요.\n\n" + "\n".join(problems))
            return
        if not environment_ready(self, "일괄 신고"):
            return
        out = self.out_text()
        if out:
            try:
                Path(out).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                QMessageBox.warning(self, "일괄 신고", f"저장 폴더를 만들 수 없습니다: {exc}")
                return
        self.check = check
        self.waiting = [box for box in self.boxes if box.scan()]
        self.plans, self.approved = [], []
        if self.waiting:
            self.next_plan()
        else:
            self.run_batch()

    def next_plan(self):
        box = self.current = self.waiting.pop(0)
        self.launch("split", self.split_command(box), f"▶ 칸 {box.number} 스캔 나누는 안 만들기(쓰지 않음): {box.scan().name}")

    def next_apply(self):
        box, plan, chosen = self.approved.pop(0)
        self.current = box
        self.launch("apply", self.split_command(box, chosen, plan["digest"]), f"▶ 칸 {box.number} 스캔 나누기: {chosen}")

    def run_batch(self):
        count = sum(len(box.filings()) for box in self.boxes)
        message = f"▶ 일괄 검증 {count}건 (제출하지 않음)" if self.check else f"▶ 일괄 신고 {count}건"
        self.launch("batch", self.command(self.check), message)

    def launch(self, stage: str, command: list[str], message: str):
        process = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        self.cancel_file = stopping.new_cancel_file()  # 하위 명령(홈택스·위택스)도 물려받는다
        env.insert(stopping.CANCEL_ENV, self.cancel_file)
        process.setProcessEnvironment(env)
        process.setWorkingDirectory(str(ROOT))
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self.read_output)
        process.finished.connect(self.process_finished)
        process.errorOccurred.connect(self.process_error)
        self.stage = stage
        self.output = ""
        stopping.reset_compare_alert(self)  # 앞 신고의 대조 경고를 새 신고에 남기지 않는다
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
        stopping.show_compare_alerts(self)

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.set_busy(False)
            self.log.appendPlainText("✖ 신고 실행 도구를 시작하지 못했습니다. Python 실행 환경을 확인하세요.")

    def process_finished(self, _code, _status):
        self.set_busy(False)
        stopping.clear_compare_alert(self)
        if self.cancelled:
            if self.stage == "batch":
                self.log.appendPlainText("■ 취소했습니다. 제출 단계였던 파일은 접수됐을 수 있습니다. "
                                         "홈택스·위택스 신고내역에서 확인하세요. 자동 재제출하지 않습니다. 「제출 여부 확인 필요」로 "
                                         "막힌 파일은 홈택스·위택스 신고 창에서 그 파일로 다시 진행하면 풀 수 있습니다.")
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
        box = self.current
        if not isinstance(result, dict) or not isinstance(result.get("people"), list):
            self.log.appendPlainText(f"✖ 칸 {box.number} 스캔 나누는 안을 만들지 못했습니다: "
                                     f"{error or '결과를 읽지 못했습니다.'} 제출한 것은 없습니다.")
            return
        self.plans.append((box, result))
        if self.waiting:
            self.next_plan()
            return
        if self.check:
            self.log.appendPlainText("■ 검증이라 스캔은 나누지 않았습니다. 「일괄 신고 진행」 때 이 안을 다시 보여 줍니다.")
            self.run_batch()
            return
        approved = []
        for index, (box, plan) in enumerate(self.plans):  # 모든 칸을 승인받은 뒤에야 쓴다
            label = f"칸 {box.number} · {box.owner()}"
            chosen = self.confirm_split(plan, label, index == len(self.plans) - 1)
            if not chosen:
                self.log.appendPlainText(f"■ {label} 나누기를 취소했습니다. 파일을 쓰거나 제출한 것은 없습니다.")
                return
            approved.append((box, plan, chosen))
        self.approved = approved
        self.next_apply()

    def confirm_split(self, result: dict, label: str = "", last: bool = True) -> str:
        """승인한 쪽 범위. 취소하면 빈 문자열."""
        dialog = SplitDialog(result, self, label, last)
        return dialog.chosen() if dialog.exec() == QDialog.DialogCode.Accepted else ""

    def apply_done(self, result, error: str):
        box = self.current
        if not isinstance(result, dict) or not isinstance(result.get("files"), list):
            self.approved = []
            self.log.appendPlainText(f"✖ 칸 {box.number} 스캔을 나누지 못했습니다: {error or '결과를 읽지 못했습니다.'} "
                                     "제출한 것은 없습니다.")
            return
        box.take(Path(result["scan"]))
        attachments = [Path(f["path"]) for f in result["files"] if f.get("kind") == "첨부서류"]
        rejected = self.add_paths(attachments, box)
        if rejected:
            self.approved = []
            self.log.appendPlainText("✖ 나눈 첨부서류를 칸에 넣지 못했습니다: " + " / ".join(rejected) + " 제출한 것은 없습니다.")
            return
        written = ", ".join(Path(f["path"]).name for f in result["files"])
        note = "" if attachments else " 첨부서류 쪽이 없어 이 칸은 첨부서류를 내지 않습니다."
        self.log.appendPlainText(f"■ 칸 {box.number} 스캔을 나눴습니다: {written}.{note}")
        if self.approved:
            self.next_apply()
        else:
            self.run_batch()

    def batch_done(self, result, error: str):
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            self.log.appendPlainText(f"✖ 일괄 신고 중단: {error or '결과를 읽지 못했습니다.'} 신고내역에서 접수 여부를 확인하세요.")
            return
        lines = []
        folders = set()
        for item in result["items"]:
            path = Path(item["path"])
            box = self.box_of(path)
            line = f"{STATUS.get(item['status'], item['status'])} · {path.name}"
            if box is not None:
                line = f"칸 {box.number} · {line}"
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
        if getattr(self, "stage", "") == "batch" and stopping.waiting_for_user(getattr(self, "output", "")):
            # 「제출 대기」 중이면 정상 종료 길(되돌림 포함)을 먼저 타게 하고, 끝나지 않으면 그때 트리째 끝낸다
            Path(self.cancel_file).touch()
            self.cancel_button.setEnabled(False)
            self.log.appendPlainText("■ 취소 요청을 보냈습니다. 제출 단추를 누르기 전인지 확인하고 멈춥니다.")
            QTimer.singleShot(stopping.GRACE_MS, self.force_stop)
            return
        self.force_stop()

    def force_stop(self):
        if self.process is None or self.process.state() == QProcess.ProcessState.NotRunning:
            return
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
