"""Drobne elementy interfejsu wspólne dla paneli."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QLocale, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QGridLayout, QHBoxLayout, QMessageBox, QPushButton, QSpinBox,
                               QToolButton, QVBoxLayout, QWidget)

from ..i18n import tr
from ..core.model import layer_color
from . import theme

# proste ikony 24x24 rysowane kreską
_P = {
    "select": '<path d="M5 3l14 9-6 1.5L10 20z" fill="#33415c"/>',
    "node": '<path d="M5 19C5 8 19 16 19 5"/><rect x="3" y="17" width="4" height="4" fill="#fff"/>'
            '<rect x="17" y="3" width="4" height="4" fill="#fff"/>',
    "tabs": '<path d="M4 15V6h16v12h-6M10 18H4"/><path d="M10 18h4" stroke="#ff7a00" stroke-width="3.5"/>'
            '<path d="M8 3l5 3-5 3z" fill="#2fbf5b" stroke="#12813a"/>',
    "line": '<path d="M4 19L10 7l5 8 5-10"/>',
    "rect": '<rect x="4" y="6" width="16" height="12"/>',
    "ellipse": '<ellipse cx="12" cy="12" rx="9" ry="7"/>',
    "polygon": '<path d="M12 3l8 5v8l-8 5-8-5V8z"/>',
    "text": '<path d="M5 6V4h14v2M12 4v16M9 20h6"/>',
    "measure": '<path d="M3 15L15 3l6 6L9 21zM7 11l2 2M10 8l3 3M13 5l2 2"/>',
    "laser": '<circle cx="12" cy="12" r="6" stroke="#d00"/><path d="M12 2v20M2 12h20" stroke="#d00"/>',
    "new": '<path d="M6 3h8l4 4v14H6zM14 3v4h4"/>',
    "open": '<path d="M3 19V5h6l2 2h8v3M3 19l3-9h16l-3 9z"/>',
    "save": '<path d="M4 4h13l3 3v13H4zM8 4v5h7V4M7 20v-7h10v7"/>',
    "import": '<path d="M12 3v11M8 10l4 4 4-4M4 16v4h16v-4"/>',
    "export": '<path d="M12 14V3M8 7l4-4 4 4M4 16v4h16v-4"/>',
    "undo": '<path d="M9 5L4 10l5 5M4 10h10a5 5 0 010 10h-3"/>',
    "redo": '<path d="M15 5l5 5-5 5M20 10H10a5 5 0 000 10h3"/>',
    "copy": '<rect x="8" y="8" width="12" height="12"/><path d="M16 8V4H4v12h4"/>',
    "paste": '<rect x="5" y="5" width="14" height="16"/><path d="M9 3h6v4H9zM8 12h8M8 16h8"/>',
    "delete": '<path d="M5 7h14M9 7V4h6v3M7 7l1 13h8l1-13"/>',
    "group": '<rect x="3" y="3" width="18" height="18" stroke-dasharray="3 2"/>'
             '<rect x="6" y="6" width="7" height="7"/><circle cx="15" cy="15" r="3.5"/>',
    "ungroup": '<rect x="3" y="3" width="8" height="8"/><circle cx="16.5" cy="16.5" r="4.5"/>',
    "fit": '<path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/>',
    "fitsel": '<path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/><rect x="8" y="8" width="8" '
              'height="8" stroke-dasharray="2 2"/>',
    "preview": '<rect x="3" y="4" width="18" height="13"/><path d="M8 21h8M12 17v4M10 8l5 2.5-5 2.5z"/>',
    "settings": '<circle cx="12" cy="12" r="3.5"/><path d="M12 3v4M12 17v4M3 12h4M17 12h4M5.6 5.6l3 3'
                'M15.4 15.4l3 3M18.4 5.6l-3 3M8.6 15.4l-3 3"/>',
    "camera": '<rect x="3" y="7" width="18" height="13"/><circle cx="12" cy="13.5" r="4"/>'
              '<path d="M8 7l1.5-3h5L16 7"/>',
    "marks": '<rect x="3" y="3" width="18" height="18" stroke-dasharray="3 2"/><circle cx="8" cy="8" r="2.6" '
             'fill="#33415c"/><path d="M16 11v10M11 16h10" stroke="#d00"/>',
    "array": '<rect x="4" y="4" width="6" height="6"/><rect x="14" y="4" width="6" height="6"/>'
             '<rect x="4" y="14" width="6" height="6"/><rect x="14" y="14" width="6" height="6"/>',
    "circ": '<circle cx="12" cy="4.5" r="2.5"/><circle cx="19" cy="10" r="2.5"/><circle cx="16.5" '
            'cy="18.5" r="2.5"/><circle cx="7.5" cy="18.5" r="2.5"/><circle cx="5" cy="10" r="2.5"/>',
    "offset": '<rect x="3" y="3" width="18" height="18" rx="4"/><rect x="7.5" y="7.5" width="9" height="9"/>',
    "union": '<path d="M3 3h12v6h6v12H9v-6H3z" fill="#b9d2f5"/>',
    "subtract": '<path d="M3 3h12v6H9v6H3z" fill="#b9d2f5"/><path d="M15 9h6v12H9v-6" '
                'stroke-dasharray="2 2"/>',
    "intersect": '<rect x="3" y="3" width="12" height="12" stroke-dasharray="2 2"/><rect x="9" y="9" '
                 'width="12" height="12" stroke-dasharray="2 2"/><rect x="9" y="9" width="6" '
                 'height="6" fill="#b9d2f5"/>',
    "left": '<path d="M4 3v18"/><rect x="7" y="5" width="13" height="5"/><rect x="7" y="14" width="8" height="5"/>',
    "right": '<path d="M20 3v18"/><rect x="4" y="5" width="13" height="5"/><rect x="9" y="14" width="8" height="5"/>',
    "hcenter": '<path d="M12 3v18"/><rect x="5" y="5" width="14" height="5" fill="#fff"/>'
               '<rect x="8" y="14" width="8" height="5" fill="#fff"/>',
    "top": '<path d="M3 4h18"/><rect x="5" y="7" width="5" height="13"/><rect x="14" y="7" width="5" height="8"/>',
    "bottom": '<path d="M3 20h18"/><rect x="5" y="4" width="5" height="13"/><rect x="14" y="9" width="5" height="8"/>',
    "vcenter": '<path d="M3 12h18"/><rect x="5" y="5" width="5" height="14" fill="#fff"/>'
               '<rect x="14" y="8" width="5" height="8" fill="#fff"/>',
    "disth": '<path d="M3 3v18M21 3v18"/><rect x="9" y="6" width="6" height="12"/>',
    "distv": '<path d="M3 3h18M3 21h18"/><rect x="6" y="9" width="12" height="6"/>',
    "fliph": '<path d="M12 3v18" stroke-dasharray="2 2"/><path d="M9 6v12H3zM15 6v12h6z"/>',
    "flipv": '<path d="M3 12h18" stroke-dasharray="2 2"/><path d="M6 9h12V3zM6 15h12v6z"/>',
    "rotl": '<path d="M5 12a7 7 0 107-7H7M10 2L7 5l3 3"/>',
    "rotr": '<path d="M19 12a7 7 0 11-7-7h5M14 2l3 3-3 3"/>',
    "center": '<rect x="3" y="4" width="18" height="16"/><path d="M12 8v8M8 12h8"/>',
    "home": '<path d="M3 12l9-8 9 8M6 10v10h12V10"/>',
    "up": '<path d="M12 20V5M6 11l6-6 6 6"/>', "down": '<path d="M12 4v15M6 13l6 6 6-6"/>',
    "lt": '<path d="M20 12H5M11 6l-6 6 6 6"/>', "rt": '<path d="M4 12h15M13 6l6 6-6 6"/>',
    "ul": '<path d="M19 19L6 6M6 14V6h8"/>', "ur": '<path d="M5 19L18 6M10 6h8v8"/>',
    "dl": '<path d="M19 5L6 18M6 10v8h8"/>', "dr": '<path d="M5 5l13 13M18 10v8h-8"/>',
    "start": '<path d="M7 4l13 8-13 8z" fill="#1d9a3e" stroke="#1d9a3e"/>',
    "pause": '<path d="M8 5v14M16 5v14" stroke="#c77700" stroke-width="4"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" fill="#d32020" stroke="#d32020"/>',
    "frame": '<rect x="4" y="5" width="16" height="14" stroke-dasharray="3 2"/>'
             '<circle cx="4" cy="5" r="2" fill="#d00" stroke="#d00"/>',
    "hull": '<path d="M5 9l7-5 7 4 1 7-6 5-8-2z" stroke-dasharray="3 2"/>'
            '<circle cx="5" cy="9" r="2" fill="#d00" stroke="#d00"/>',
    "send": '<path d="M3 12L21 4l-6 17-3-7z"/>',
    "lock": '<rect x="5" y="11" width="14" height="9"/><path d="M8 11V8a4 4 0 018 0v3"/>',
}
_cache: dict[str, QIcon] = {}
APP_ICON = Path(__file__).resolve().parents[1] / "zasoby" / "ikona.svg"


def clear_icons():
    _cache.clear()


def icon(name: str) -> QIcon:
    if name in _cache:
        return _cache[name]
    ic = QIcon()
    if name == "app":                                       # znak programu, ten sam co w pliku exe
        r = QSvgRenderer(str(APP_ICON))
        for sz in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256):
            pm = QPixmap(sz, sz)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            r.render(p, QRectF(0, 0, sz, sz))
            p.end()
            ic.addPixmap(pm)
    if name in _P:
        col, body = theme.cur["icon"], _P[name]
        if theme.cur["win"] == theme.DARK["win"]:         # wypełnienia ikon w ciemnym motywie
            body = body.replace("#fff", theme.DARK["bar"]).replace("#b9d2f5", "#3d5a86")
        body = body.replace("#33415c", col)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
               f'stroke="{col}" stroke-width="1.6" stroke-linejoin="round" '
               f'stroke-linecap="round">{body}</svg>')
        r = QSvgRenderer(QByteArray(svg.encode()))
        for sz in (24, 48):
            for mode, op in ((QIcon.Mode.Normal, 1.0), (QIcon.Mode.Disabled, 0.3)):
                pm = QPixmap(sz, sz)
                pm.fill(Qt.GlobalColor.transparent)
                p = QPainter(pm)
                p.setOpacity(op)
                r.render(p, QRectF(0, 0, sz, sz))
                p.end()
                ic.addPixmap(pm, mode)
    _cache[name] = ic
    return ic


def swatch(i: int, size=16) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(QColor(layer_color(i)))
    p = QPainter(pm)
    p.setPen(QPen(QColor("#555"), 1))
    p.drawRect(0, 0, size - 1, size - 1)
    p.end()
    return QIcon(pm)


class Num(QDoubleSpinBox):
    """Pole liczbowe: przyjmuje kropkę i przecinek, kółko myszy działa tylko po kliknięciu."""

    def __init__(self, value=0.0, lo=-1e6, hi=1e6, dec=2, step=1.0, suffix="", tip=""):
        super().__init__()
        self.setLocale(QLocale.c())
        self.setDecimals(dec)
        self.setRange(lo, hi)
        self.setSingleStep(step)
        self.setValue(value)
        self.setSuffix(suffix)
        self.setKeyboardTracking(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumWidth(74)
        if tip:
            self.setToolTip(tip)

    def wheelEvent(self, e):
        super().wheelEvent(e) if self.hasFocus() else e.ignore()

    def validate(self, s, pos):
        return super().validate(s.replace(",", "."), pos)

    def valueFromText(self, s):
        return super().valueFromText(s.replace(",", "."))

    def textFromValue(self, v):
        t = super().textFromValue(v)
        return t.rstrip("0").rstrip(".") if "." in t else t

    def set(self, v):
        self.blockSignals(True)
        self.setValue(v)
        self.blockSignals(False)


class SpeedNum(Num):
    """Prędkość: w programie zawsze mm/s, na ekranie w jednostkach maszyny (GCC: % maksymalnej)."""

    def __init__(self, dev=None, value=0.0):
        super().__init__(0, 0.1, 5000, 2, 1, " mm/s")
        self.k, self._raw = 1.0, value
        self.set_device(dev, value)

    def set_device(self, dev, mm_s=None):
        v = self.mm_s() if mm_s is None else mm_s
        self.blockSignals(True)
        pct = dev is not None and dev.kind == "gcc"
        self.k = max(1.0, dev.max_speed) / 100 if pct else 1.0
        self.setRange(0.1, 100 if pct else 5000)
        self.setDecimals(1 if pct else 2)
        self.setSuffix(" %" if pct else " mm/s")
        self.setToolTip(tr("Procent maksymalnej prędkości maszyny, jak w sterowniku GCC") if pct else "")
        self.set_mm_s(v)
        self.blockSignals(False)

    def mm_s(self) -> float:
        # nietknięte pole oddaje dokładnie to, co dostało, bez zaokrąglenia do 0,1 %
        same = abs(round(self._raw / self.k, self.decimals()) - self.value()) < 1e-9
        return self._raw if same else self.value() * self.k

    def set_mm_s(self, v: float):
        self._raw = float(v)
        self.setValue(v / self.k)


class Int(QSpinBox):
    def __init__(self, value=0, lo=0, hi=9999, suffix="", tip=""):
        super().__init__()
        self.setRange(lo, hi)
        self.setValue(value)
        self.setSuffix(suffix)
        self.setKeyboardTracking(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if tip:
            self.setToolTip(tip)

    def wheelEvent(self, e):
        super().wheelEvent(e) if self.hasFocus() else e.ignore()


class Combo(QComboBox):
    """Lista wyboru z kluczami; kółko myszy nie zmienia wartości przypadkiem."""

    def __init__(self, items, value=None):
        super().__init__()
        for k, t in (items.items() if isinstance(items, dict) else items):
            self.addItem(t, k)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if value is not None:
            self.set(value)

    def wheelEvent(self, e):
        e.ignore()

    def key(self):
        return self.currentData()

    def set(self, k):
        i = self.findData(k)
        self.blockSignals(True)
        self.setCurrentIndex(max(0, i))
        self.blockSignals(False)


def button(text="", ic=None, fn=None, tip="", check=False, size=None) -> QPushButton:
    b = QPushButton(text)
    if ic:
        b.setIcon(icon(ic))
        b.setIconSize(QSize(size or 18, size or 18))
    if fn:
        b.clicked.connect(lambda *_: fn())
    if tip:
        b.setToolTip(tip)
    b.setCheckable(check)
    b.setAutoDefault(False)
    return b


def tool(ic, fn, tip, size=20) -> QToolButton:
    b = QToolButton()
    b.setIcon(icon(ic))
    b.setIconSize(QSize(size, size))
    b.setToolTip(tip)
    b.setAccessibleName(tip)
    b.setAutoRaise(True)
    b.clicked.connect(lambda *_: fn())
    return b


def row(*ws, stretch=False) -> QWidget:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(4)
    for x in ws:
        h.addWidget(x)
    if stretch:
        h.addStretch()
    return w


def vbox(w: QWidget, margin=6) -> QVBoxLayout:
    v = QVBoxLayout(w)
    v.setContentsMargins(margin, margin, margin, margin)
    v.setSpacing(6)
    return v


class Dots(QWidget):
    """Wybór jednego z 9 punktów odniesienia."""
    changed = Signal(int, int)

    def __init__(self, value=(1, 1), size=54):
        super().__init__()
        self.value = tuple(value)
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr("Punkt odniesienia"))

    def set(self, v):
        self.value = tuple(v)
        self.update()

    def _pt(self, c, r):
        s = self.width()
        return 8 + c * (s - 16) / 2, 8 + r * (s - 16) / 2

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#9aa5b4"), 1))
        s = self.width()
        p.drawRect(8, 8, s - 16, s - 16)
        for c in range(3):
            for r in range(3):
                x, y = self._pt(c, r)
                on = (c, r) == self.value
                p.setBrush(QColor("#0a8f3c") if on and self.isEnabled() else QColor("white"))
                k = 5 if on else 3.5
                p.drawEllipse(QRectF(x - k, y - k, 2 * k, 2 * k))
        p.end()

    def mousePressEvent(self, e):
        s = (self.width() - 16) / 2
        c = min(2, max(0, round((e.position().x() - 8) / s)))
        r = min(2, max(0, round((e.position().y() - 8) / s)))
        self.value = (c, r)
        self.update()
        self.changed.emit(c, r)


class Form(QDialog):
    """Dialog z formularzem: pola dodawane przez add(klucz, etykieta, widget)."""

    def __init__(self, parent, title, note="", ok="OK"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.f: dict[str, QWidget] = {}
        v = QVBoxLayout(self)
        if note:
            from PySide6.QtWidgets import QLabel
            la = QLabel(note)
            la.setWordWrap(True)
            v.addWidget(la)
        self.form = QFormLayout()
        v.addLayout(self.form)
        self.extra = QVBoxLayout()
        v.addLayout(self.extra)
        self.bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setText(ok)
        self.bb.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Anuluj"))
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        v.addWidget(self.bb)

    def add(self, key, label, w):
        self.f[key] = w
        self.form.addRow(label, w)
        return w

    def val(self, key):
        return value_of(self.f[key])

    def ask(self) -> bool:
        return self.exec() == QDialog.DialogCode.Accepted


def value_of(w):
    from PySide6.QtWidgets import QCheckBox, QLineEdit, QPlainTextEdit
    if isinstance(w, Combo):
        return w.key()
    if isinstance(w, SpeedNum):
        return w.mm_s()
    if isinstance(w, (Num, Int)):
        return w.value()
    if isinstance(w, QCheckBox):
        return w.isChecked()
    if isinstance(w, QLineEdit):
        return w.text()
    if isinstance(w, QPlainTextEdit):
        return w.toPlainText()
    if isinstance(w, Dots):
        return w.value
    raise TypeError(type(w))


def set_value(w, v):
    from PySide6.QtWidgets import QCheckBox, QLineEdit, QPlainTextEdit
    w.blockSignals(True)
    if isinstance(w, (Combo, Dots)):
        w.set(v)
    elif isinstance(w, Int):
        w.setValue(int(v))
    elif isinstance(w, SpeedNum):
        w.set_mm_s(float(v))
    elif isinstance(w, Num):
        w.setValue(float(v))
    elif isinstance(w, QCheckBox):
        w.setChecked(bool(v))
    elif isinstance(w, QLineEdit):
        w.setText(str(v))
    elif isinstance(w, QPlainTextEdit):
        w.setPlainText(str(v))
    w.blockSignals(False)


def on_change(w, fn):
    from PySide6.QtWidgets import QCheckBox, QLineEdit, QPlainTextEdit
    if isinstance(w, Combo):
        w.currentIndexChanged.connect(lambda *_: fn())
    elif isinstance(w, (Num, Int)):
        w.valueChanged.connect(lambda *_: fn())
    elif isinstance(w, QCheckBox):
        w.toggled.connect(lambda *_: fn())
    elif isinstance(w, (QLineEdit, QPlainTextEdit)):
        w.textChanged.connect(lambda *_: fn())
    elif isinstance(w, Dots):
        w.changed.connect(lambda *_: fn())


def ask(parent, title, text, yes=tr("Tak"), no=tr("Anuluj"), danger=False) -> bool:
    m = QMessageBox(parent)
    m.setWindowTitle(title)
    m.setText(text)
    m.setIcon(QMessageBox.Icon.Warning if danger else QMessageBox.Icon.Question)
    y = m.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
    n = m.addButton(no, QMessageBox.ButtonRole.RejectRole)
    m.setDefaultButton(n if danger else y)
    m.setEscapeButton(n)
    m.exec()
    return m.clickedButton() is y


def warn(parent, text, title="LaserPilot", detail=""):
    m = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=parent)
    if detail:
        m.setDetailedText(detail)
    m.addButton("OK", QMessageBox.ButtonRole.AcceptRole)
    m.exec()


def grid(w: QWidget, margin=6) -> QGridLayout:
    g = QGridLayout(w)
    g.setContentsMargins(margin, margin, margin, margin)
    g.setSpacing(4)
    return g
