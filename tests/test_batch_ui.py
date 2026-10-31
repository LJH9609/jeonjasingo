import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from submit_ui import batch as ui_batch
from submit_ui.qt_app import configure_application
from submit_ui.batch import BatchDialog, SplitDialog

RRN = b"9001011234567"  # 가상 번호


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    configure_application(instance)
    return instance


def transfer_filing(path: Path, name: str) -> Path:
    """01 레코드 72~101바이트에 성명을 둔 가상 양도소득세 신고 파일."""
    path.write_bytes(b"01C116300" + RRN + b" " * 49 + name.encode("cp949").ljust(30) + b"\r\n")
    return path


def gift_filing(path: Path, name: str) -> Path:
    """02 레코드 23~52바이트에 수증자 성명을 둔 가상 증여세 신고 파일(01 레코드 성명은 세무대리인)."""
    path.write_bytes(b"01G101500" + RRN + b" " * 36 + "대리인".encode("cp949").ljust(30) + b"\r\n"
                     + b"02G101500" + RRN + name.encode("cp949").ljust(30) + b"\r\n")
    return path


def local_filing(path: Path, name: str) -> Path:
    """02 레코드 23~52바이트에 신고인 성명을 둔 가상 위택스 신고 파일."""
    path.write_bytes(b"01C116300" + b" " * 28 + "대리인".encode("cp949").ljust(30) + b"\r\n"
                     + b"02C116300" + RRN + name.encode("cp949").ljust(30) + b"\r\n")
    return path


def pdf(path: Path) -> Path:
    path.write_bytes(b"%PDF")
    return path


def labels(box) -> list[str]:
    return [box.files.item(i).text() for i in range(box.files.count())]


@pytest.fixture
def window(app, monkeypatch):
    dialog = BatchDialog()
    monkeypatch.setattr(ui_batch.QDesktopServices, "openUrl", lambda url: None)
    launched = []
    monkeypatch.setattr(dialog, "launch", lambda stage, command, message: launched.append((stage, command)))
    monkeypatch.setattr(ui_batch, "python_command", lambda: ["py", "-u"])
    dialog.launched = launched
    yield dialog
    dialog.deleteLater()


# ---------- 칸 ----------

def test_window_starts_with_one_box_and_adds_up_to_four(window):
    assert len(window.boxes) == 1 and not window.boxes[0].delete_button.isEnabled()
    for _ in range(5):
        window.add_box()
    assert len(window.boxes) == 4 and not window.add_box_button.isEnabled()
    assert [box.title() for box in window.boxes] == ["칸 1", "칸 2", "칸 3", "칸 4"]
    window.remove_box(window.boxes[1])
    assert [box.title() for box in window.boxes] == ["칸 1", "칸 2", "칸 3"] and window.add_box_button.isEnabled()


def test_box_holds_one_filing_one_local_filing_and_one_pdf(window, tmp_path):
    box = window.boxes[0]
    transfer, local = transfer_filing(tmp_path / "양도_가상일.01", "가상일"), local_filing(tmp_path / "지방_가상일.Y13", "가상일")
    scan = pdf(tmp_path / "20261030_155357.pdf")
    assert window.add_paths([scan, local, transfer], box) == []
    assert labels(box) == ["[양도소득세]  양도_가상일.01", "[지방소득세]  지방_가상일.Y13", "[스캔(나눠서 첨부)]  20261030_155357.pdf"]
    assert box.title() == "칸 1 · 가상일 양도소득세"
    rejected = window.add_paths([gift_filing(tmp_path / "증여_가상일.01", "가상일"), pdf(tmp_path / "첨부서류.pdf"),
                                 local_filing(tmp_path / "지방2.Y13", "가상일")], box)
    assert ["새 칸에 넣으세요" in rejected[0], "PDF는 하나" in rejected[1], ".Y13)은 하나" in rejected[2]] == [True] * 3
    other = window.add_box()
    assert "이미 칸 1에 있습니다" in window.add_paths([transfer], other)[0] and not other.paths()
    assert window.add_paths([transfer], box) == [] and box.paths().count(transfer) == 1  # 같은 칸에 다시 넣으면 겹치지 않는다


def test_dropped_files_are_put_into_boxes_by_taxpayer(window, tmp_path):
    # 시작 창·양도석사·창 바깥에 놓은 파일: .Y13은 같은 사람의 양도소득세 칸, PDF는 이름에 성명이 든 칸으로 간다.
    first, second = transfer_filing(tmp_path / "양도_가상일.01", "가상일"), transfer_filing(tmp_path / "양도_가상이.01", "가상이")
    first_local, second_local = local_filing(tmp_path / "지방_가상일.Y13", "가상일"), local_filing(tmp_path / "지방_가상이.Y13", "가상이")
    paper, scan = pdf(tmp_path / "가상이님_첨부서류.pdf"), pdf(tmp_path / "20261030_155357.pdf")
    rejected = window.add_paths([second_local, paper, scan, first, first_local, second])
    assert [box.paths() for box in window.boxes] == [[first, first_local], [second, second_local, paper]]
    assert len(rejected) == 1 and "어느 칸의 PDF인지" in rejected[0]  # 이름 없는 스캔은 사람이 칸을 고른다
    gift = gift_filing(tmp_path / "증여_가상이.01", "가상이")  # 같은 사람의 다른 세목은 새 칸이다
    assert window.add_paths([gift]) == [] and window.boxes[2].paths() == [gift]


def test_a_lone_box_takes_an_unnamed_scan_and_a_fifth_filing_is_refused(window, tmp_path):
    filing, scan = gift_filing(tmp_path / "증여_가상일.01", "가상일"), pdf(tmp_path / "20261030_155357.pdf")
    assert window.add_paths([scan, filing]) == [] and window.boxes[0].paths() == [filing, scan]
    more = [transfer_filing(tmp_path / f"{i}.01", name) for i, name in enumerate(["가상이", "가상삼", "가상사", "가상오"])]
    rejected = window.add_paths(more)
    assert len(window.boxes) == 4 and len(rejected) == 1 and "4개까지" in rejected[0]


def test_start_stops_before_running_anything_when_a_box_is_wrong(window, tmp_path, monkeypatch):
    told = []
    monkeypatch.setattr(ui_batch.QMessageBox, "warning", lambda parent, title, text: told.append(text))
    first, second = window.boxes[0], window.add_box()
    third, fourth = window.add_box(), window.add_box()
    window.add_paths([transfer_filing(tmp_path / "a.01", "가상일"), local_filing(tmp_path / "a.Y13", "가상이"),
                      pdf(tmp_path / "가상이님_첨부서류.pdf")], first)
    window.add_paths([transfer_filing(tmp_path / "b.01", "가상이")], second)
    window.add_paths([pdf(tmp_path / "첨부서류.pdf")], third)
    estate = tmp_path / "e.01"
    estate.write_bytes(b"01G101000" + RRN + b"\r\n")
    window.add_paths([estate, pdf(tmp_path / "상속 스캔.pdf")], fourth)
    window.start()
    assert window.launched == [] and len(told) == 1
    for text in ("칸 1: 위택스 신고 파일의 신고인(가상이)이 홈택스 신고 파일의 신고인(가상일)과 다릅니다.",
                 "칸 1: PDF 이름의 성명(가상이)이 칸의 신고인(가상일)과 다릅니다.",
                 "칸 3: PDF를 낼 홈택스 신고 파일(.01)이 없습니다.", "칸 4: 상속세는 첨부서류를 자동으로 내지 않습니다.",
                 "저장 폴더를 정하세요"):
        assert text in told[0]


def test_command_passes_box_files_and_pairs_each_attachment_with_its_box(window, tmp_path):
    first, second = window.boxes[0], window.add_box()
    transfer, local = transfer_filing(tmp_path / "양도_가상일.01", "가상일"), local_filing(tmp_path / "지방_가상일.Y13", "가상일")
    gift, paper = gift_filing(tmp_path / "증여_가상일.01", "가상일"), pdf(tmp_path / "첨부서류.pdf")
    window.add_paths([transfer, local], first)
    window.add_paths([gift, paper], second)  # 같은 사람의 증여세 칸: 짝은 이름이 아니라 칸이 정한다
    command = window.command()
    assert command[command.index("-m") + 1:] == ["hometax.batch", str(transfer), str(local), str(gift),
                                                 "--attach", str(gift), str(paper)]
    window.out_dir.setText(str(tmp_path / "out"))
    assert window.command()[-2:] == ["--out", str(tmp_path / "out")]
    check = window.command(check=True)  # 검증만: 저장 폴더는 넘기지 않는다
    assert check[check.index("-m") + 1:check.index("-m") + 3] == ["hometax.batch", "--check"] and "--out" not in check
    window.start()
    assert window.launched[-1][0] == "batch"


def test_summary_lists_each_file_status_with_its_box(window, tmp_path):
    local = local_filing(tmp_path / "지방소득세_가상.Y13", "가상일")
    window.add_paths([transfer_filing(tmp_path / "양도_가상.01", "가상일"), local])
    receipt = pdf(tmp_path / "납부서.pdf")
    items = [{"path": str(local), "site": "wetax", "tax": "지방소득세", "status": "saved",
              "message": "", "files": {"payment": str(receipt)}},
             {"path": str(tmp_path / "양도_가상.01"), "site": "hometax", "tax": "양도소득세", "status": "failed",
              "message": "검증 오류", "files": {}}]
    window.output = "STEP x\nRESULT " + json.dumps({"items": items}, ensure_ascii=False) + "\n"
    window.process_finished(1, None)
    text = window.summary.text()
    assert "칸 1 · 완료 · 지방소득세_가상.Y13" in text and "칸 1 · 실패 · 양도_가상.01 — 검증 오류" in text


def test_cancel_ends_the_whole_process_tree(window, monkeypatch):
    killed = []

    class Running:
        def state(self):
            return ui_batch.QProcess.ProcessState.Running

        def processId(self):
            return 4321

        def kill(self):
            killed.append("parent")

    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: killed.append(args))
    window.process = Running()
    window.cancel()
    assert killed == [["taskkill", "/PID", "4321", "/T", "/F"], "parent"] and window.cancelled


def test_files_are_not_taken_while_running(window, tmp_path):
    window.set_busy(True)
    rejected = window.add_paths([transfer_filing(tmp_path / "a.01", "가상일")])
    assert "진행 중" in rejected[0] and window.paths() == [] and not window.add_box_button.isEnabled()
    window.set_busy(False)


# ---------- 스캔 나누기 ----------

@pytest.fixture
def scans(window, tmp_path):
    """칸 1: 가상일 증여세 + 스캔, 칸 2: 가상이 양도소득세 + 스캔. 프로세스는 띄우지 않고 명령만 기록한다."""
    window.add_box()
    window.out_dir.setText(str(tmp_path / "out"))
    made = []
    for box, filing in zip(window.boxes, [gift_filing(tmp_path / "증여_가상일.01", "가상일"),
                                          transfer_filing(tmp_path / "양도_가상이.01", "가상이")]):
        scan = pdf(tmp_path / f"스캔_{box.number}.pdf")
        assert window.add_paths([filing, scan], box) == []
        made.append((filing, scan))
    return made


def finish(window, stage: str, result: dict | None, error: str = ""):
    window.stage = stage
    window.output = (f"ERROR {error}\n" if error else "") + (
        "RESULT " + json.dumps(result, ensure_ascii=False) + "\n" if result is not None else "")
    window.process_finished(0, None)


def preview(scan: Path, name: str = "가상일", flags=()) -> dict:
    return {"scan": str(scan), "pages": 6, "digest": "ab" * 32, "flags": list(flags), "names": [name],
            "people": [{"name": name}], "spec": f"{name}:1-2/3-6", "lines": [f"{name} 신고서 1~2쪽: …"]}


def split_files(tmp_path: Path, name: str, scan: Path) -> dict:
    """`hometax.split --apply`의 결과: 저장 폴더에 쓴 그 사람의 신고서·첨부서류."""
    folder = tmp_path / "out"
    folder.mkdir(exist_ok=True)
    return {"scan": str(scan), "files": [{"name": name, "kind": kind, "path": str(pdf(folder / f"{name}님_{kind}.pdf")),
                                          "pages": [1], "reused": False} for kind in ("신고서", "첨부서류")]}


def test_scans_need_an_output_folder_before_anything_runs(window, scans, monkeypatch):
    told = []
    monkeypatch.setattr(ui_batch.QMessageBox, "warning", lambda parent, title, text: told.append(text))
    window.out_dir.setText("")
    window.start()
    assert window.launched == [] and "저장 폴더를 정하세요" in told[0]
    window.start(check=True)  # 검증은 쓰지 않으므로 저장 폴더 없이 안만 본다
    assert window.launched[0][0] == "split"


def test_every_box_is_read_then_approved_before_any_split_and_the_batch_gets_box_pairs(window, scans, tmp_path, monkeypatch):
    (gift, first_scan), (transfer, second_scan) = scans
    shown = []
    monkeypatch.setattr(window, "confirm_split",
                        lambda result, label="", last=True: shown.append((label, last)) or result["spec"])
    window.start()
    out = str(tmp_path / "out")
    assert window.launched == [("split", ["py", "-u", "-m", "hometax.split", str(first_scan), str(gift), "--out", out])]
    finish(window, "split", preview(first_scan, "가상일"))
    assert shown == [] and window.launched[-1] == ("split", ["py", "-u", "-m", "hometax.split", str(second_scan),
                                                              str(transfer), "--out", out])
    finish(window, "split", preview(second_scan, "가상이"))
    assert shown == [("칸 1 · 가상일", False), ("칸 2 · 가상이", True)]  # 두 칸의 안을 모두 승인받은 뒤에야 쓴다
    stage, command = window.launched[-1]
    assert stage == "apply" and command[-4:] == ["--apply", "가상일:1-2/3-6", "--digest", "ab" * 32]
    assert str(first_scan) in command and str(gift) in command

    finish(window, "apply", split_files(tmp_path, "가상일", first_scan))
    assert window.launched[-1][0] == "apply" and str(second_scan) in window.launched[-1][1]
    finish(window, "apply", split_files(tmp_path, "가상이", second_scan))
    stage, command = window.launched[-1]
    first_attach, second_attach = str(tmp_path / "out" / "가상일님_첨부서류.pdf"), str(tmp_path / "out" / "가상이님_첨부서류.pdf")
    assert stage == "batch" and command[command.index("-m") + 1:] == [
        "hometax.batch", str(gift), str(transfer), "--attach", str(gift), first_attach,
        "--attach", str(transfer), second_attach, "--out", out]
    assert "신고서.pdf" not in " ".join(command)
    assert [box.paths() for box in window.boxes] == [[gift, Path(first_attach)], [transfer, Path(second_attach)]]


def test_cancelled_or_failed_split_writes_and_submits_nothing(window, scans, monkeypatch):
    monkeypatch.setattr(window, "confirm_split", lambda result, label="", last=True: "" if "가상이" in label else result["spec"])
    window.start()
    finish(window, "split", preview(scans[0][1], "가상일"))
    finish(window, "split", preview(scans[1][1], "가상이"))
    assert [stage for stage, _ in window.launched] == ["split", "split"]  # 둘째 칸을 취소하면 첫 칸도 나누지 않는다
    assert "칸 2 · 가상이 나누기를 취소했습니다" in window.log.toPlainText()
    finish(window, "split", None, "Windows OCR 한국어 언어팩이 없습니다")
    finish(window, "apply", None, "쪽 범위가 스캔 6쪽을 한 번씩 모두 덮어야 합니다")
    assert [stage for stage, _ in window.launched] == ["split", "split"]
    assert window.boxes[0].scan() == scans[0][1]  # 스캔은 칸에 그대로 남는다
    assert window.log.toPlainText().count("제출한 것은 없습니다") == 3


def test_check_shows_every_plan_without_splitting_and_checks_the_filings(window, scans, monkeypatch):
    monkeypatch.setattr(window, "confirm_split", lambda *args: pytest.fail("검증에서는 나누기를 묻지 않는다"))
    window.start(check=True)
    finish(window, "split", preview(scans[0][1], "가상일", ["가상일: 신고서 뒤에 첨부서류 쪽이 없습니다."]))
    finish(window, "split", preview(scans[1][1], "가상이"))
    stage, command = window.launched[-1]
    assert stage == "batch" and command[command.index("-m") + 1:] == ["hometax.batch", "--check", str(scans[0][0]),
                                                                       str(scans[1][0])]


def test_split_dialog_needs_an_explicit_ack_when_the_plan_has_flags(app, tmp_path):
    clean = SplitDialog(preview(tmp_path / "s.pdf"), label="칸 1 · 가상일", last=False)
    assert clean.ack is None and clean.ok.isEnabled() and clean.chosen() == "가상일:1-2/3-6"
    assert clean.ok.text() == "승인하고 다음 칸 보기" and "칸 1 · 가상일" in clean.windowTitle()
    clean.spec.setText("  ")
    assert not clean.ok.isEnabled()
    flagged = SplitDialog(preview(tmp_path / "s.pdf", flags=["가상일: 신고서 뒤에 첨부서류 쪽이 없습니다."]))
    assert flagged.ack is not None and not flagged.ok.isEnabled() and flagged.ok.text() == "나누고 신고 진행"
    flagged.ack.setChecked(True)
    assert flagged.ok.isEnabled()
    flagged.spec.setText("가상일:/1-6")
    assert flagged.chosen() == "가상일:/1-6"
    clean.deleteLater()
    flagged.deleteLater()


@pytest.mark.parametrize("text, problem", [
    ("가상일:1-2/3-5", "한 번씩 모두"),
    ("남남:1-2/3-6", "신고인이 아닙니다"),
    ("가상일 1-4", "형식이 맞지 않습니다"),
])
def test_split_dialog_checks_an_edited_range_before_closing(app, tmp_path, text, problem):
    # 틀린 쪽 범위로 닫히면 나누기 명령이 실패하고 OCR부터 다시 해야 한다. 창에서 바로 알린다.
    dialog = SplitDialog(preview(tmp_path / "s.pdf"))
    dialog.spec.setText(text)
    dialog.accept()
    assert problem in dialog.problem.text() and dialog.result() != SplitDialog.DialogCode.Accepted
    dialog.spec.setText("가상일:1-4/5-6")
    dialog.accept()
    assert dialog.result() == SplitDialog.DialogCode.Accepted
    dialog.deleteLater()
