r"""전자신고 실행: .venv\Scripts\python.exe main.py [hometax|wetax|batch] [--tax 세목] [신고파일...]

인수 없이 실행하면 시작 창을 연다. 양도석사의 「홈택스 신고」·「위택스 신고」·「일괄 신고」 버튼은
이 파일을 인수와 함께 실행한다(양도석사 `yangdoseoksa/submit_launcher.py`).
"""

import argparse
from pathlib import Path
import subprocess
import sys


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="홈택스·위택스 전자신고")
    parser.add_argument("kind", nargs="?", choices=("hometax", "wetax", "batch"), help="바로 열 신고 창")
    parser.add_argument("files", nargs="*", type=Path, help="신고 파일")
    parser.add_argument("--tax", default="", help="홈택스 세목(양도소득세·증여세·상속세)")
    parser.add_argument("--self-test", action="store_true", help="자동 검증 실행")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.self_test:
        return subprocess.call([sys.executable, "-m", "pytest", "-q"], cwd=Path(__file__).parent)

    from PySide6.QtWidgets import QApplication

    from submit_ui.main_window import MainWindow
    from submit_ui.qt_app import configure_application

    app = QApplication(sys.argv[:1])
    configure_application(app)
    window = MainWindow()
    window.show()
    if args.kind:
        window.open(args.kind, args.tax, args.files)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
