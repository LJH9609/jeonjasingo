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
    assert [str(p) for p in batch.paths()] == [str(local), str(filing)]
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
    assert [batch.files.item(i).text().split("]")[0] + "]" for i in range(batch.files.count())] == [
        "[양도소득세]", "[증여세]", "[상속세]", "[지방소득세]"]
    assert batch.paths() == [transfer, gift, inherit, local]
    assert len(told) == 1 and all(name in told[0] for name in ("빈파일.01", "모름.Y11", "폴더"))
    _drop(batch, [transfer, local])  # 일괄 신고 창에 다시 놓아도 겹치지 않는다
    assert batch.paths() == [transfer, gift, inherit, local]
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
