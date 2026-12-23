"""Właściwości zaznaczonego kształtu, edytor tekstu, pasek liczbowy."""
from __future__ import annotations

import math

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QLabel, QPlainTextEdit, QToolBar, QWidget)

from ..i18n import tr
from ..core import geometry as g
from ..core.model import Shape, matrix_angle
from .widgets import (Combo, Dots, Form, Int, Num, button, on_change, set_value, value_of, vbox)


class TextDialog(Form):
    def __init__(self, parent, p: dict, variables: dict):
        super().__init__(parent, tr("Tekst"), tr("Pola zmienne: {serial:4} numer, {data}, {czas}, {csv:1} "
                                          "kolumna z pliku CSV."))
        t = QPlainTextEdit(p.get("text", ""))
        t.setMinimumSize(380, 90)
        self.vars = variables
        self.add("text", tr("Treść"), t)
        fams = QFontDatabase.families()
        font = Combo([(f, f) for f in fams], p.get("font", "Arial"))
        font.setEditable(True)
        self.add("font", tr("Czcionka"), font)
        self.add("size", tr("Wysokość liter"), Num(p.get("size", 10), 0.2, 2000, 2, 1, " mm"))
        self.add("bold", "", QCheckBox(tr("Pogrubiona")))
        self.add("italic", "", QCheckBox(tr("Kursywa")))
        self.add("upper", "", QCheckBox(tr("Wielkie litery")))
        self.add("weld", "", QCheckBox(tr("Zespawaj nachodzące litery")))
        self.add("spacing", tr("Odstęp liter"), Num(p.get("spacing", 0), -100, 500, 2, 0.5, " mm"))
        self.add("line", tr("Odstęp wierszy"), Num(p.get("line", 1), 0.2, 10, 2, 0.1))
        self.add("bend", tr("Promień łuku (0 = prosto)"), Num(p.get("bend", 0), -5000, 5000, 1, 10, " mm"))
        self.add("align", tr("Wyrównanie"), Combo({"left": tr("do lewej"), "center": tr("do środka"),
                                              "right": tr("do prawej")}, p.get("align", "center")))
        for k in ("bold", "italic", "upper", "weld"):
            set_value(self.f[k], p.get(k, False))
        t.setFocus()
        t.selectAll()

    def params(self) -> dict:
        from ..core.text import expand_variables, has_variables
        d = {k: value_of(w) for k, w in self.f.items() if k != "font"}
        d["font"] = self.f["font"].currentText()
        d["shown"] = expand_variables(d["text"], self.vars) if has_variables(d["text"]) else ""
        return d


class PropsPanel(QWidget):
    """Pola zależne od rodzaju zaznaczonego kształtu."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.v = vbox(self, 6)
        self.body = None
        self.shape: Shape | None = None
        self.f = {}
        self.key = None
        self.refresh()

    def refresh(self):
        sel = self.win.canvas.sel
        s = sel[0] if len(sel) == 1 else None
        key = (id(s), s.kind) if s else ("n", len(sel) > 0)
        if key != self.key:
            self.key = key
            self.shape = s
            self._build(sel)
        self._load()

    def _build(self, sel):
        if self.body:
            self.v.removeWidget(self.body)
            self.body.hide()
            self.body.deleteLater()
        self.body = QWidget()
        f = self.fl = QFormLayout(self.body)
        self.v.insertWidget(0, self.body)
        if self.v.count() == 1:
            self.v.addStretch()
        self.f = {}
        s = self.shape
        if not sel:
            f.addRow(QLabel(tr("Nic nie zaznaczono.")))
            return
        add = self._add
        if s:
            names = {"rect": tr("Prostokąt"), "ellipse": tr("Elipsa"), "polygon": tr("Wielokąt / gwiazda"),
                     "path": tr("Ścieżka"), "text": tr("Tekst"), "image": tr("Obraz"), "group": tr("Grupa")}
            f.addRow(QLabel(f"<b>{names[s.kind]}</b>"))
            if s.kind == "rect":
                add("w", tr("Szerokość"), Num(0, 0.001, 1e5, 3, 1, " mm"))
                add("h", tr("Wysokość"), Num(0, 0.001, 1e5, 3, 1, " mm"))
                add("r", tr("Promień narożników"), Num(0, -1e4, 1e4, 3, 1, " mm",
                                                   tr("Wartość ujemna wycina narożniki do środka")))
            elif s.kind == "ellipse":
                add("rx", tr("Promień X"), Num(0, 0.001, 1e5, 3, 1, " mm"))
                add("ry", tr("Promień Y"), Num(0, 0.001, 1e5, 3, 1, " mm"))
            elif s.kind == "polygon":
                add("n", tr("Liczba boków"), Int(6, 3, 200))
                add("r", tr("Promień"), Num(0, 0.001, 1e5, 3, 1, " mm"))
                add("star", tr("Gwiazda (0 = brak)"), Num(0, 0, 0.99, 2, 0.05, "",
                                                      tr("Promień wewnętrzny względem zewnętrznego")))
            elif s.kind == "text":
                f.addRow(button(tr("Edytuj tekst..."), "text", lambda: self.win.edit_text(s, 0, 0)))
                add("size", tr("Wysokość liter"), Num(10, 0.2, 2000, 2, 1, " mm"))
                add("spacing", tr("Odstęp liter"), Num(0, -100, 500, 2, 0.5, " mm"))
                add("bend", tr("Promień łuku"), Num(0, -5000, 5000, 1, 10, " mm"))
                add("weld", tr("Zespawanie"), QCheckBox(tr("tak")))
            elif s.kind == "image":
                add("brightness", tr("Jasność"), Num(0, -100, 100, 0, 5))
                add("contrast", tr("Kontrast"), Num(0, -100, 100, 0, 5))
                add("gamma", "Gamma", Num(1, 0.1, 5, 2, 0.1))
                add("invert", tr("Negatyw"), QCheckBox(tr("tak")))
                f.addRow(button(tr("Trasuj obraz..."), "node", self.win.trace_dialog))
            elif s.kind == "path":
                n = sum(len(q[2]) for q in s.p["path"])
                op = sum(1 for q in s.p["path"] if not q[0])
                f.addRow(QLabel(tr("Ścieżek: {a}, odcinków: {n}, otwartych: {op}", a=len(s.p['path']), n=n, op=op)))
        else:
            f.addRow(QLabel(tr("<b>Zaznaczono: {a}</b>", a=len(sel))))
        add("power", tr("Skala mocy"), Num(100, 0, 100, 1, 5, " %",
                                       tr("Moc tego kształtu względem ustawień warstwy")))
        add("order", tr("Priorytet cięcia"), Int(0, -999, 999, "", tr("Wyższa liczba = wcześniej")))
        add("locked", tr("Blokada"), QCheckBox(tr("nie przesuwaj")))

    def _add(self, k, label, w):
        self.f[k] = w
        self.fl.addRow(label, w)
        on_change(w, lambda k=k: self._changed(k))

    def _load(self):
        sel = self.win.canvas.sel
        if not sel:
            return
        s = sel[0]
        for k, w in self.f.items():
            if k in ("power", "order"):
                leaf = next(s.leaves())[0]
                set_value(w, getattr(leaf, k))
            elif k == "locked":
                set_value(w, s.locked)
            else:
                if isinstance(w, (Num, Int)) and w.hasFocus() and abs(w.value() - s.p.get(k, 0)) < 1e-9:
                    continue
                set_value(w, s.p.get(k, 1.0 if k == "gamma" else 0))

    def _changed(self, k):
        c = self.win.canvas
        v = value_of(self.f[k])
        c.doc.checkpoint()
        for s in c.sel:
            if k in ("power", "order"):
                for q, _ in s.leaves():
                    setattr(q, k, v)
            elif k == "locked":
                s.locked = v
            else:
                s.set_param(**{k: v})
        c.doc_changed()
        c.selection_changed.emit()


class NumberBar(QToolBar):
    """X, Y, szerokość, wysokość i kąt zaznaczenia (współrzędne maszyny)."""

    def __init__(self, win):
        super().__init__(tr("Wymiary"))
        self.setObjectName("wymiary")
        self.win = win
        self.dots = Dots((1, 1), 42)
        self.dots.changed.connect(lambda *_: self.refresh())
        self.addWidget(self.dots)
        self.x, self.y = Num(0, -1e5, 1e5, 3, 1), Num(0, -1e5, 1e5, 3, 1)
        self.w, self.h = Num(0, 0, 1e5, 3, 1), Num(0, 0, 1e5, 3, 1)
        self.a = Num(0, -360, 360, 2, 5, "°")
        self.keep = QCheckBox(tr("proporcje"))
        self.keep.setChecked(True)
        for t, w in (("X", self.x), ("Y", self.y), (tr("Szer."), self.w), (tr("Wys."), self.h)):
            self.addWidget(QLabel(f" {t} "))
            w.setMinimumWidth(84)
            self.addWidget(w)
        self.addWidget(self.keep)
        self.addWidget(QLabel(tr("  Obrót ")))
        self.addWidget(self.a)
        self.x.valueChanged.connect(self._move)
        self.y.valueChanged.connect(self._move)
        self.w.valueChanged.connect(lambda: self._size(True))
        self.h.valueChanged.connect(lambda: self._size(False))
        self.a.valueChanged.connect(self._rot)
        self.refresh()

    def _box(self):
        c = self.win.canvas
        return c.fast_bbox(c.sel) if c.sel else None

    def _ref(self, b):
        c, r = self.dots.value
        return b[0] + (b[2] - b[0]) * c / 2, b[1] + (b[3] - b[1]) * r / 2

    def refresh(self):
        b = self._box()
        on = b is not None and not any(s.locked for s in self.win.canvas.sel)
        for w in (self.x, self.y, self.w, self.h, self.a):
            w.setEnabled(on)
        if not b:
            return
        x, y = self.win.settings.device.to_machine(*self._ref(b))
        self.x.set(x)
        self.y.set(y)
        self.w.set(b[2] - b[0])
        self.h.set(b[3] - b[1])
        s = self.win.canvas.sel
        self.a.set(-matrix_angle(s[0].m) if len(s) == 1 else 0)

    def _apply(self, m):
        c = self.win.canvas
        c.doc.checkpoint()
        for s in c.sel:
            s.transform(m)
        c.doc_changed()
        c.selection_changed.emit()

    def _move(self):
        if b := self._box():
            px, py = self._ref(b)
            x, y = self.win.settings.device.from_machine(self.x.value(), self.y.value())
            self._apply(g.translate(x - px, y - py))

    def _size(self, width):
        b = self._box()
        if not b:
            return
        w, h = b[2] - b[0], b[3] - b[1]
        sx = self.w.value() / w if w > 1e-6 and self.w.value() > 1e-3 else 1
        sy = self.h.value() / h if h > 1e-6 and self.h.value() > 1e-3 else 1
        if self.keep.isChecked():
            sx = sy = sx if width else sy
        elif width:
            sy = 1
        else:
            sx = 1
        if not (math.isclose(sx, 1) and math.isclose(sy, 1)):
            self._apply(g.scale_at(sx, sy, *self._ref(b)))

    def _rot(self):
        b, s = self._box(), self.win.canvas.sel
        if b:
            cur = -matrix_angle(s[0].m) if len(s) == 1 else 0
            self._apply(g.rotate_at(cur - self.a.value(), *self._ref(b)))
