"""Okno „O programie” z zakładkami: AI, licencja freeware, biblioteki, zmiany, plany."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QDialog, QLabel, QTabWidget, QTextBrowser, QVBoxLayout

from .. import APP_NAME, __version__
from ..i18n import tr
from .widgets import button, icon, row

ROOT = Path(__file__).resolve().parents[2]


def _read(name: str) -> str:
    try:
        return (ROOT / name).read_text(encoding="utf-8")
    except OSError:
        return tr("Brak pliku {f} w folderze programu.", f=name)


class AboutDialog(QDialog):
    def __init__(self, win, tab=0):
        super().__init__(win)
        self.setWindowTitle(tr("O programie"))
        self.resize(780, 560)
        v = QVBoxLayout(self)
        pic = QLabel()
        pic.setPixmap(icon("app").pixmap(64, 64))
        head = QLabel(f"<span style='font-size:17pt;font-weight:600'>{APP_NAME} {__version__}</span><br>"
                      + tr("Program na licencji <b>freeware</b>: bezpłatny do użytku prywatnego i w firmie."))
        v.addWidget(row(pic, head, stretch=True))
        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)
        self._page(tr("O programie"), "<p>" + tr("Projektowanie, cięcie i grawerowanie laserem CO2 na sterownikach "
                                               "Ruida i GCC LaserPro Spirit, z odczytem znaczników druku z kamery.")
                   + "</p><p>" + tr("<b>Program został stworzony przy użyciu sztucznej inteligencji (AI).</b> Zanim "
                                    "użyjesz go do prawdziwej pracy, wypróbuj go na symulatorze i na odpadzie.")
                   + "</p><p>" + tr("Program niezależny, niezwiązany z firmami LightBurn Software, Ruida "
                                    "Technology ani GCC. Opisy protokołów: projekty wymienione w zakładce "
                                    "Biblioteki.")
                   + "</p><p>" + tr("Program możesz przetłumaczyć na swój język: Edycja, Ustawienia programu, "
                                    "Pliki tłumaczeń.") + "</p>", "html")
        self._page(tr("Licencja"), _read("LICENCJA.txt"), "text")
        self._page(tr("Biblioteki"), _read("LICENCJE-BIBLIOTEK.txt"), "text")
        self._page(tr("Zmiany"), _read("ZMIANY.md"), "md")
        self._page(tr("Kolejne wersje"), _read("PLANY.md"), "md")
        self.tabs.setCurrentIndex(tab)
        v.addWidget(row(button(tr("Zamknij"), fn=self.accept)), alignment=Qt.AlignmentFlag.AlignRight)

    def _page(self, title, body, kind):
        t = QTextBrowser()
        t.setOpenExternalLinks(True)
        if kind == "html":
            t.setHtml(body)
        elif kind == "md":
            t.setMarkdown(body)
        else:
            f = QFont("Consolas", 9)
            f.setStyleHint(QFont.StyleHint.Monospace)
            t.setFont(f)
            t.setLineWrapMode(QTextBrowser.LineWrapMode.NoWrap)
            t.setPlainText(body)
        self.tabs.addTab(t, title)
