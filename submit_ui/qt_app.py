import os
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLocale, Qt, QTranslator
from PySide6.QtGui import QFont, QFontDatabase


def install_korean_translations(app):
    """Qt 기본 단추(저장·취소·확인·예·아니요)와 파일 대화상자를 한국어로 표시한다."""
    translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    installed = []
    for name in ("qtbase_ko", "qt_ko"):
        translator = QTranslator(app)
        if translator.load(name, translations):
            app.installTranslator(translator)
            installed.append(translator)
    # 번역기가 살아 있어야 하므로 app에 매달아 둔다.
    app.korean_translators = installed
    return installed


def configure_application(app):
    # Offscreen Qt does not enumerate the Windows font collection.
    for name in ("malgun.ttf", "malgunbd.ttf", "gulim.ttc"):
        path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / name
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))
    QLocale.setDefault(QLocale(QLocale.Language.Korean, QLocale.Country.SouthKorea))
    install_korean_translations(app)
    app.setApplicationName("전자신고")
    app.setOrganizationName("JeonjaSingo")
    # 화면 스타일시트가 글자색을 어둡게 고정하므로 Windows 다크 모드를 따르지 않고 밝은 바탕으로 고정한다.
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setStyle("Fusion")
    app.setPalette(app.style().standardPalette())
    app.setFont(QFont("Malgun Gothic", 10))
