from submit_ui.main_window import MainWindow
from submit_ui.qt_app import configure_application
from PySide6.QtWidgets import QApplication

import main


def _app():
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    return app


def test_open_fills_the_file_of_each_dialog(tmp_path):
    _app()
    window = MainWindow()
    filing = tmp_path / "증여_가상_20260914_G101500.01"
    local = tmp_path / "지방소득세_가상.Y13"
    hometax = window.open("hometax", "증여세", [filing])
    assert hometax.tax == "증여세" and hometax.path.text() == str(filing)
    assert window.open("hometax", "증여세") is hometax  # 같은 세목은 같은 창
    assert window.open("wetax", files=[local]).path.text() == str(local)
    batch = window.open("batch", files=[local, filing, local])
    assert [str(p) for p in batch.paths()] == [str(local), str(filing)]
    for dialog in (hometax, window.wetax_dialog, batch):
        dialog.close()
    window.close()


def test_command_line_matches_the_yangdoseoksa_launcher(tmp_path):
    # 양도석사 yangdoseoksa/submit_launcher.py가 이 꼴로 실행한다. 바꾸면 그쪽도 함께 바꾼다.
    filing = tmp_path / "양도.01"
    args = main.build_parser().parse_args(["hometax", "--tax", "양도소득세", str(filing)])
    assert (args.kind, args.tax, args.files) == ("hometax", "양도소득세", [filing])
    args = main.build_parser().parse_args(["batch", "a.Y13", "b.01"])
    assert args.kind == "batch" and [p.name for p in args.files] == ["a.Y13", "b.01"]
    assert main.build_parser().parse_args([]).kind is None
