from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication, QMessageBox

import main
from submit_ui.main_window import MainWindow
from submit_ui.qt_app import configure_application


def _app():
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    return app


def _filing(folder, name: str, head: bytes):
    path = folder / name
    path.write_bytes(head + b"0" * 40 + b"\r\n")
    return path


def _drop(widget, paths):
    data = QMimeData()
    data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    widget.dropEvent(event)


def test_open_fills_the_file_of_each_dialog(tmp_path, monkeypatch):
    _app()
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    window = MainWindow()
    filing = _filing(tmp_path, "증여_가상_20260914_G101500.01", b"01G101500")
    local = _filing(tmp_path, "지방소득세_가상.Y13", b"")
    hometax = window.open("hometax", "증여세", [filing])
    assert hometax.tax == "증여세" and hometax.path.text() == str(filing)
    assert window.open("hometax", "증여세") is hometax  # 같은 세목은 같은 창
    assert window.open("wetax", files=[local]).path.text() == str(local)
    batch = window.open("batch", files=[local, filing, local])
    # 신고인 성명을 못 읽는 가상 파일이라 사람마다 묶지 못하고 .01부터 칸을 하나씩 잡는다. 같은 파일은 한 번만 넣는다.
    assert [box.paths() for box in batch.boxes] == [[filing], [local]]
    for dialog in (hometax, window.wetax_dialog, batch):
        dialog.close()
    window.close()


def test_dropped_files_are_sorted_by_their_form_code_not_their_name(tmp_path, monkeypatch):
    _app()
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda parent, title, text: told.append(text))
    window = MainWindow()
    # 파일 이름이 아니라 01 레코드 서식코드로 세목을 정한다.
    transfer = _filing(tmp_path, "아무이름1.01", b"01C116300")
    gift = _filing(tmp_path, "아무이름2.01", b"01G101500")
    inherit = _filing(tmp_path, "아무이름3.01", b"01G101000")
    local = _filing(tmp_path, "지방.Y13", b"")
    empty = tmp_path / "빈파일.01"
    empty.write_bytes(b"")
    other = _filing(tmp_path, "모름.Y11", b"01C116300")
    folder = tmp_path / "폴더"
    folder.mkdir()
    _drop(window, [transfer, gift, inherit, local, empty, other, folder])
    batch = window.batch_dialog
    assert [box.files.item(0).text().split("]")[0] + "]" for box in batch.boxes] == [
        "[양도소득세]", "[증여세]", "[상속세]", "[지방소득세]"]
    assert batch.paths() == [transfer, gift, inherit, local]
    assert len(told) == 1 and all(name in told[0] for name in ("빈파일.01", "모름.Y11", "폴더"))
    _drop(batch, [transfer, local])  # 일괄 신고 창에 다시 놓아도 겹치지 않는다
    assert batch.paths() == [transfer, gift, inherit, local]
    batch.close()
    window.close()


def test_dropped_filings_of_two_people_fill_one_box_each(tmp_path, monkeypatch):
    # 양도석사·시작 창이 넘긴 여러 사람의 파일: .01마다 칸 하나, .Y13은 같은 신고인의 양도소득세 칸(2026-10-31).
    _app()
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    window = MainWindow()
    rrn = b"9001011234567"  # 가상 번호
    names = {}
    for name in ("가상일", "가상이"):
        names[name] = (_filing(tmp_path, f"양도_{name}.01", b"01C116300" + rrn + b" " * 49 + name.encode("cp949").ljust(30)),
                       _filing(tmp_path, f"지방소득세_{name}.Y13", b"01C116300" + b" " * 28 + b"\r\n02C116300" + rrn
                               + name.encode("cp949").ljust(30)))
    _drop(window, [names["가상이"][1], names["가상일"][0], names["가상일"][1], names["가상이"][0]])
    batch = window.batch_dialog
    assert [box.paths() for box in batch.boxes] == [list(names["가상일"]), list(names["가상이"])]
    assert [box.title() for box in batch.boxes] == ["칸 1 · 가상일 양도소득세", "칸 2 · 가상이 양도소득세"]
    batch.close()
    window.close()


def test_command_line_matches_the_yangdoseoksa_launcher(tmp_path):
    # 양도석사 yangdoseoksa/submit_launcher.py가 이 꼴로 실행한다. 바꾸면 그쪽도 함께 바꾼다.
    filing = tmp_path / "양도.01"
    args = main.build_parser().parse_args(["hometax", "--tax", "양도소득세", str(filing)])
    assert (args.kind, args.tax, args.files) == ("hometax", "양도소득세", [filing])
    args = main.build_parser().parse_args(["batch", "a.Y13", "b.01"])
    assert args.kind == "batch" and [p.name for p in args.files] == ["a.Y13", "b.01"]
    assert main.build_parser().parse_args([]).kind is None
