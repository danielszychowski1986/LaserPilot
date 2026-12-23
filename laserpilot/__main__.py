"""Uruchomienie: python -m laserpilot [plik]"""
import sys
import traceback

from . import i18n
from .i18n import tr


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--test":
        from .autotest import run
        return run(sys.argv[2])
    from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
    from PySide6.QtWidgets import QApplication, QMessageBox

    from . import APP_NAME
    from .core.devices import Settings, config_dir
    from .ui import theme
    from .ui.main import MainWindow

    if sys.platform == "win32":             # własna ikona na pasku zadań także przy uruchomieniu z Pythona
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LaserPilot")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    settings = Settings()
    theme.apply(app, settings.ui.get("theme", "auto"))
    qt = QTranslator(app)
    if qt.load(QLocale(i18n.lang), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(qt)

    def hook(t, v, tb):
        text = "".join(traceback.format_exception(t, v, tb))
        with open(config_dir() / "bledy.log", "a", encoding="utf-8") as f:
            f.write(text + "\n")
        if app.thread().isCurrentThread():
            QMessageBox.critical(None, APP_NAME, tr("Wystąpił błąd programu:\n{v}\n\nSzczegóły "
                                                    "zapisano w {a}", v=v, a=config_dir() / 'bledy.log'))
    sys.excepthook = hook

    w = MainWindow(settings)
    w._recent()
    w.show()
    if len(sys.argv) > 1:
        fn = sys.argv[1]
        w.open_path(fn) if fn.lower().endswith((".lpr", ".lbrn", ".lbrn2")) else w.import_paths([fn])
    else:
        w.offer_recovery()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
