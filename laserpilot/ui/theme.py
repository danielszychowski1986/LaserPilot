"""Motyw jasny i ciemny. Domyślnie zgodny z ustawieniem systemu."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette

LIGHT = dict(win="#f3f5f7", bar="#eaeef2", title="#e0e6ec", base="#ffffff", alt="#f6f8fa", text="#1c2530",
             dim="#8b95a1", line="#b9c2cc", btn="#ffffff", hover="#e6effb", press="#cfe0f7", check="#bcd3f2",
             accent="#2f6fde", icon="#33415c", off="#e9edf1", warn="#9a5b00", canvas="#cfd3d8")
DARK = dict(win="#25292f", bar="#2b3037", title="#343a43", base="#1c2025", alt="#22262c", text="#e6eaf0",
            dim="#7d8794", line="#49515c", btn="#343a43", hover="#404955", press="#4b5a70", check="#3d5a86",
            accent="#4b8bf0", icon="#c9d3e2", off="#2a2f36", warn="#ffbe5c", canvas="#3a4048")
cur = dict(LIGHT)

STYLE = """
QMainWindow, QDialog, QDockWidget, QScrollArea > QWidget > QWidget {{ background:{win} }}
QMenuBar {{ background:{bar} }} QMenuBar::item:selected {{ background:{check} }}
QToolBar {{ background:{bar}; border:0; spacing:2px; padding:2px }}
QToolBar::separator {{ background:{line}; width:1px; height:1px; margin:4px }}
QToolButton {{ padding:3px; border-radius:4px; border:0 }}
QToolButton:hover {{ background:{hover} }} QToolButton:checked {{ background:{check} }}
QDockWidget::title {{ background:{title}; padding:5px; font-weight:600 }}
QPushButton {{ padding:4px 9px; border:1px solid {line}; border-radius:4px; background:{btn}; color:{text} }}
QPushButton:hover {{ background:{hover} }} QPushButton:pressed {{ background:{press} }}
QPushButton:disabled {{ color:{dim}; background:{off} }}
QGroupBox {{ border:1px solid {line}; border-radius:5px; margin-top:9px; padding-top:7px }}
QGroupBox::title {{ subcontrol-origin:margin; left:8px; font-weight:600 }}
QTableWidget, QTreeWidget, QListWidget, QPlainTextEdit {{ background:{base}; border:1px solid {line} }}
QStatusBar {{ background:{bar} }}
"""


def is_dark(app, mode: str) -> bool:
    if mode in ("light", "dark"):
        return mode == "dark"
    return app.styleHints().colorScheme() == Qt.ColorScheme.Dark


def apply(app, mode: str = "auto") -> None:
    from . import widgets
    app.setStyle("Fusion")
    app.styleHints().setColorScheme({"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}.get(
        mode, Qt.ColorScheme.Unknown))
    cur.update(DARK if is_dark(app, mode) else LIGHT)
    c = {k: QColor(v) for k, v in cur.items()}
    p, R, G = QPalette(), QPalette.ColorRole, QPalette.ColorGroup
    for role, k in ((R.Window, "win"), (R.WindowText, "text"), (R.Base, "base"), (R.AlternateBase, "alt"),
                    (R.Text, "text"), (R.Button, "btn"), (R.ButtonText, "text"), (R.Highlight, "accent"),
                    (R.Accent, "accent"), (R.ToolTipBase, "title"), (R.ToolTipText, "text"),
                    (R.PlaceholderText, "dim"), (R.Link, "accent"), (R.Mid, "line")):
        p.setColor(role, c[k])
    p.setColor(R.HighlightedText, QColor("white"))
    for role in (R.WindowText, R.Text, R.ButtonText):
        p.setColor(G.Disabled, role, c["dim"])
    app.setPalette(p)
    app.setStyleSheet(STYLE.format(**cur))
    widgets.clear_icons()
