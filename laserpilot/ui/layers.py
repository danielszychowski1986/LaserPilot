"""Panel Cięcia / Warstwy, edytor ustawień cięcia, paleta kolorów, biblioteka materiałów."""
from __future__ import annotations

import copy
import json
from dataclasses import asdict

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..i18n import tr
from ..core.devices import config_dir
from ..core.model import DITHERS, MODES, PALETTE, TOOL_BASE, Cut, layer_color
from .widgets import (Combo, Form, Int, Num, SpeedNum, ask, button, on_change, row, set_value, tool,
                      value_of, vbox, warn)


class CutForm(QWidget):
    """Pola jednej podwarstwy."""

    def __init__(self, cut: Cut, has_image: bool, dev=None):
        super().__init__()
        self.cut = cut
        self.f: dict[str, QWidget] = {}
        gcc = self.gcc = dev is not None and dev.kind == "gcc"
        self.grbl, m2 = (dev is not None and dev.kind == k for k in ("grbl", "m2"))
        self.one = self.grbl or m2                       # jedna moc na warstwę
        h = QHBoxLayout(self)
        left, right = QVBoxLayout(), QVBoxLayout()
        h.addLayout(left)
        h.addLayout(right)
        f = self.base = self._group(tr("Podstawowe"), left)
        self._add(f, "mode", tr("Tryb"), Combo(MODES))
        self._add(f, "speed", tr("Prędkość"), SpeedNum(dev))
        self._add(f, "max_power", tr("Moc maks."), Num(0, 0, 100, 1, 1, " %"))
        self._add(f, "min_power", tr("Moc min."), Num(
            0, 0, 100, 1, 1, " %", tr("Moc przy zwalnianiu na narożnikach. Poniżej ok. 8-10 % rura "
            "CO2 zwykle nie zapala się równo.")))
        self._add(f, "ppi", tr("Impulsy na cal (PPI)"), Int(400, 30, 1524, tip=tr(
            "Liczba impulsów lasera na cal linii. Więcej to gładsza krawędź, mniej to mniej ciepła. "
            "Sterownik GCC domyślnie używa 400.")))
        f.setRowVisible(self.f["ppi"], gcc)              # GCC: jedna moc na pisak i PPI
        f.setRowVisible(self.f["min_power"], not gcc and not self.one)
        self._add(f, "const_power", tr("Stała moc (M3)"), QCheckBox(tr("włączona")))
        self.f["const_power"].setToolTip(tr(
            "Zwykle wyłączona: sterownik sam zmniejsza moc, gdy głowica zwalnia (M4). Włącz, gdy cienkie cięcie "
            "nie przechodzi na narożnikach albo potrzebujesz opóźnienia na przepalenie."))
        f.setRowVisible(self.f["const_power"], self.grbl)
        self._add(f, "passes", tr("Liczba przejść"), Int(1, 1, 200))
        self._add(f, "air", tr("Nadmuch"), QCheckBox(tr("włączony")))
        f.setRowVisible(self.f["air"], not m2)
        self._add(f, "output", tr("Wyjście"), QCheckBox(tr("wykonuj tę podwarstwę")))
        self._add(f, "z_offset", tr("Przesunięcie Z"), Num(0, -100, 100, 2, 0.5, " mm", tr(
            "O ile niżej ma być ostrość na tej warstwie (plus = w głąb materiału). Po warstwie oś wraca.")))
        self._add(f, "z_step", tr("Zmiana Z co przejście"), Num(0, -50, 50, 2, 0.5, " mm", tr(
            "O tyle niżej schodzi ostrość z każdym kolejnym przejściem. Przykład: sklejka 9 mm w 3 przejściach, "
            "wpisz 3 mm.")))
        for k in ("z_offset", "z_step"):
            f.setRowVisible(self.f[k], dev is not None and dev.job_z)
        n = min(4, dev.lasers) if dev is not None and dev.kind == "ruida" else 1
        if n > 1 or not cut.laser1:
            f = self._group(tr("Lasery") if n > 1 else tr("Laser"), left)
            for i in range(1, n + 1):
                self._add(f, f"laser{i}", tr("Laser {a}", a=i), QCheckBox(tr("włączony")))
                if i > 1:
                    pw = [Num(0, 0, 100, 1, 1, " %") for _ in "ab"]
                    self.f[f"max_power{i}"], self.f[f"min_power{i}"] = pw
                    f.addRow(tr("  moc maks. / min."), row(*pw))
        left.addStretch()

        f = self.line_box = self._group(tr("Linia"), right)
        self._add(f, "kerf", tr("Kompensacja szczeliny"), Num(
            0, -10, 10, 3, 0.05, " mm", tr("Przesuwa linię na zewnątrz (+) lub do środka (-). "
            "Otwory są korygowane w przeciwną stronę.")))
        self._add(f, "perf", tr("Perforacja"), QCheckBox(tr("włączona")))
        self._add(f, "perf_on", tr("  cięcie"), Num(1, 0.01, 1000, 2, 0.5, " mm"))
        self._add(f, "perf_off", tr("  przerwa"), Num(1, 0.01, 1000, 2, 0.5, " mm"))
        self._add(f, "tabs", tr("Mostki na kształt"), Int(0, 0, 100, tip=tr(
            "Rozkładane równo przez program. Mostki w wybranych miejscach ustawisz narzędziem „Mostki i początek "
            "cięcia”; na takim konturze ta liczba nie obowiązuje.")))
        self._add(f, "tab_spacing", tr("  albo mostek co"), Num(0, 0, 10000, 1, 10, " mm", tr(
            "Odstęp mostków wzdłuż obwodu. 0 = stała liczba mostków na kształt.")))
        self._add(f, "tab_size", tr("  szerokość mostka"), Num(0.5, 0.05, 50, 2, 0.1, " mm"))
        self._add(f, "lead_in", tr("Wejście (lead-in)"), Num(0, 0, 100, 2, 0.5, " mm"))
        self._add(f, "lead_out", tr("Wyjście (lead-out)"), Num(0, 0, 100, 2, 0.5, " mm"))
        self._add(f, "overcut", tr("Zakładka na końcu"), Num(0, 0, 50, 2, 0.1, " mm"))
        self._add(f, "on_delay", tr("Opóźnienie włączenia"), Num(0, 0, 5000, 1, 10, " ms"))
        self._add(f, "off_delay", tr("Opóźnienie wyłączenia"), Num(0, 0, 5000, 1, 10, " ms"))
        for k in ("on_delay", "off_delay"):
            f.setRowVisible(self.f[k], not gcc and not m2)
        f = self.fill_box = self._group(tr("Wypełnienie"), right)
        self._add(f, "interval", tr("Odstęp linii"), Num(0.1, 0.01, 10, 4, 0.01, " mm"))
        self.lpi = Num(254, 2, 2540, 1, 10, tr(" linii/cal"))
        f.addRow("", self.lpi)
        self._add(f, "bidir", tr("Dwukierunkowo"), QCheckBox(tr("tak")))
        self._add(f, "crosshatch", tr("Kreskowanie krzyżowe"), QCheckBox(tr("tak")))
        self._add(f, "angle", tr("Kąt skanowania"), Num(0, -360, 360, 1, 45, "°"))
        self._add(f, "angle_inc", tr("Zmiana kąta co przejście"), Num(0, -360, 360, 1, 15, "°"))
        self._add(f, "fill_group", tr("Kolejność"), Combo(
            {"all": tr("wszystkie kształty razem"), "shape": tr("każdy kształt osobno")}))
        self._add(f, "ramp", tr("Stożek (pieczątki)"), Num(0, 0, 20, 2, 0.1, " mm", tr(
            "Pochyłe ścianki liter, żeby pieczątka się nie wyginała. Na tym odcinku od wzoru moc rośnie z min. do "
            "maks. Moc min. ustaw tuż powyżej progu zapłonu rury. 0 = wyłączony.")))
        self._add(f, "ramp_outer", tr("  także na zewnątrz"), QCheckBox(tr("tak")))
        self.f["ramp_outer"].setToolTip(tr("Pochyła będzie też krawędź ramki wokół wzoru. Do pieczątek zwykle "
                                           "wyłączone."))
        f = self.img_box = self._group(tr("Obraz"), right)
        self._add(f, "dither", tr("Metoda rastrowania"), Combo(DITHERS))
        self._add(f, "negative", tr("Negatyw"), QCheckBox(tr("tak")))
        self._add(f, "halftone_lpi", tr("Raster: linii/cal"), Num(40, 5, 300, 1, 5))
        self._add(f, "halftone_angle", tr("Raster: kąt"), Num(22.5, -90, 90, 1, 5, "°"))
        right.addStretch()
        for k, w in self.f.items():
            set_value(w, getattr(cut, k))
            on_change(w, self._changed)
        self.lpi.valueChanged.connect(lambda v: self.f["interval"].setValue(25.4 / v))
        self._changed()

    def _group(self, title, into):
        b = QGroupBox(title)
        f = QFormLayout(b)
        f.setVerticalSpacing(4)
        into.addWidget(b)
        f.box = b
        return f

    def _add(self, form, key, label, w):
        self.f[key] = w
        form.addRow(label, w)

    def _changed(self):
        for k, w in self.f.items():
            setattr(self.cut, k, value_of(w))
        self.lpi.set(25.4 / max(0.01, self.cut.interval))
        m = self.cut.mode
        self.line_box.box.setVisible(m == "line")
        self.fill_box.box.setVisible(m != "line")
        self.img_box.box.setVisible(m == "image")
        for k in ("perf_on", "perf_off"):
            self.f[k].setEnabled(self.cut.perf)
        self.f["tabs"].setEnabled(self.cut.tab_spacing <= 0)
        for k in ("bidir", "crosshatch", "angle", "angle_inc", "fill_group"):
            self.f[k].setEnabled(m != "offset")
        for k in ("ramp", "ramp_outer"):
            self.fill_box.setRowVisible(self.f[k], m == "fill" and not self.gcc)
        self.f["ramp_outer"].setEnabled(self.cut.ramp > 0)
        if self.one:                                     # moc min. liczy się tu tylko przy zmiennej mocy
            self.base.setRowVisible(self.f["min_power"], self.cut.ramp > 0 if m == "fill"
                                    else m == "image" and self.cut.dither == "gray")
        for k in ("on_delay", "off_delay"):
            self.f[k].setEnabled(not self.grbl or self.cut.const_power)
        for k in ("halftone_lpi", "halftone_angle"):
            self.f[k].setEnabled(self.cut.dither in ("halftone", "newsprint"))
        self.f["z_step"].setEnabled(self.cut.passes > 1)
        for i in (2, 3, 4):
            for k in ("max_power", "min_power"):
                if f"{k}{i}" in self.f:
                    self.f[f"{k}{i}"].setEnabled(getattr(self.cut, f"laser{i}"))


class CutEditor(QDialog):
    def __init__(self, parent, layer, has_image=False, dev=None, on_default=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Ustawienia cięcia - {a}", a=layer.title))
        self.layer = copy.deepcopy(layer)
        self.has_image, self.dev = has_image, dev
        v = QVBoxLayout(self)
        self.name = QLineEdit(layer.name)
        self.name.setPlaceholderText(layer.title)
        self.prio = Int(layer.priority, -99, 99, tip=tr("Wyższy priorytet wykonywany jest wcześniej"))
        v.addWidget(row(QLabel(tr("Nazwa")), self.name, QLabel(tr("Priorytet")), self.prio))
        self.tabs = QTabWidget()
        v.addWidget(self.tabs)
        v.addWidget(row(button(tr("Dodaj podwarstwę"), fn=self._add), button(tr("Usuń"), fn=self._del),
                        button(tr("Wcześniej"), fn=lambda: self._move(-1)),
                        button(tr("Później"), fn=lambda: self._move(1)), stretch=True))
        self.on_default = on_default
        if on_default:
            v.addWidget(row(button(tr("Ustaw jako domyślne"), fn=self._default,
                                   tip=tr("Nowe projekty dostaną te ustawienia na tej warstwie")),
                            button(tr("Wczytaj fabryczne"), fn=self._factory), stretch=True))
        v.addWidget(row(button("OK", fn=self.accept), button(tr("Anuluj"), fn=self.reject)))
        self._fill()

    def _fill(self, cur=0):
        self.tabs.clear()
        for i, c in enumerate(self.layer.cuts):
            self.tabs.addTab(CutForm(c, self.has_image, self.dev), f"{i + 1}. {MODES[c.mode]}")
        self.tabs.setCurrentIndex(cur)

    def _default(self):
        self.layer.name = self.name.text().strip()
        self.on_default(copy.deepcopy(self.layer))
        self.setWindowTitle(tr("Ustawienia cięcia - {a}", a=self.layer.title) + "  ✔ " + tr("zapisano jako domyślne"))

    def _factory(self):
        self.layer.cuts = [Cut()]
        self.name.clear()
        self._fill()

    def _add(self):
        i = self.tabs.currentIndex()
        self.layer.cuts.insert(i + 1, copy.deepcopy(self.layer.cuts[i]))
        self._fill(i + 1)

    def _del(self):
        if len(self.layer.cuts) > 1:
            i = self.tabs.currentIndex()
            del self.layer.cuts[i]
            self._fill(max(0, i - 1))

    def _move(self, d):
        i = self.tabs.currentIndex()
        c = self.layer.cuts
        if 0 <= i + d < len(c):
            c[i], c[i + d] = c[i + d], c[i]
            self._fill(i + d)

    def accept(self):
        self.layer.name = self.name.text().strip()
        self.layer.priority = self.prio.value()
        super().accept()


class LayersPanel(QWidget):
    """Lista warstw w kolejności wykonywania + szybka edycja."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.clip = None
        v = vbox(self, 4)
        self.t = QTableWidget(0, 6)
        self.t.setHorizontalHeaderLabels(["", tr("Warstwa"), tr("Tryb"), tr("Pręd. / Moc"), tr("Wyjście"), tr("Widok")])
        self.t.verticalHeader().hide()
        self.t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.t.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.t.setMinimumHeight(110)
        v.addWidget(self.t, 1)
        side = row(tool("up", lambda: self._move(-1), tr("Wcześniej")),
                   tool("down", lambda: self._move(1), tr("Później")),
                   button(tr("Edytuj..."), fn=self.edit), button(tr("Kopiuj"), fn=self._copy),
                   button(tr("Wklej"), fn=self._paste),
                   button(tr("Zaznacz"), fn=self._select, tip=tr("Zaznacz kształty tej warstwy")),
                   stretch=True)
        v.addWidget(side)
        q = QFormLayout()
        q.setVerticalSpacing(3)
        self.speed = SpeedNum(win.settings.device)
        self.pmax = Num(0, 0, 100, 1, 1, " %")
        self.pmin = Num(0, 0, 100, 1, 1, " %")
        self.interval = Num(0.1, 0.01, 10, 4, 0.01, " mm")
        self.passes = Int(1, 1, 200)
        self.mode = Combo(MODES)
        q.addRow(tr("Tryb"), self.mode)
        q.addRow(tr("Prędkość"), self.speed)
        self.pow_l = QLabel(tr("Moc maks. / min."))
        q.addRow(self.pow_l, row(self.pmax, self.pmin))
        q.addRow(tr("Odstęp / przejścia"), row(self.interval, self.passes))
        self.quick = QWidget()
        self.quick.setLayout(q)
        v.addWidget(self.quick)
        self._loading = False
        for w in (self.mode, self.speed, self.pmax, self.pmin, self.interval, self.passes):
            on_change(w, self._quick)
        self.t.itemSelectionChanged.connect(self._load_quick)
        self.t.cellDoubleClicked.connect(lambda r, c: self.edit() if c < 4 else None)
        self.t.cellClicked.connect(self._cell)

    @property
    def doc(self):
        return self.win.canvas.doc

    def current(self):
        r = self.t.currentRow()
        return self.rows[r] if 0 <= r < len(self.rows) else None

    rows: list[int] = []

    def refresh(self):
        cur = self.current()
        self.rows = self.doc.used_layers()
        self._loading = True
        self.t.setRowCount(len(self.rows))
        for r, i in enumerate(self.rows):
            la = self.doc.layers[i]
            c = la.cuts[0]
            it = QTableWidgetItem(f"{i:02d}" if i < TOOL_BASE else la.title)
            col = QColor(layer_color(i))
            it.setBackground(col)
            it.setForeground(QColor("white" if col.lightness() < 140 else "black"))
            self.t.setItem(r, 0, it)
            self.t.setItem(r, 1, QTableWidgetItem(la.title))
            m = MODES[c.mode] + (f" +{len(la.cuts) - 1}" if len(la.cuts) > 1 else "")
            self.t.setItem(r, 2, QTableWidgetItem(tr("pomocnicza") if la.is_tool else m))
            self.t.setItem(r, 3, QTableWidgetItem("" if la.is_tool
                                                  else f"{self.win.settings.device.speed_text(c.speed, False)}"
                                                       f" / {c.max_power:g}"))
            for k, on in ((4, la.output and not la.is_tool), (5, la.show)):
                q = QTableWidgetItem("✔" if on else "—")
                q.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                q.setForeground(QColor("#2fa34c") if on else QColor("#d05050"))
                self.t.setItem(r, k, q)
        self._loading = False
        if cur in self.rows:
            self.t.selectRow(self.rows.index(cur))
        elif self.rows:
            self.t.selectRow(0)
        self._load_quick()

    def device_changed(self):
        """Inna maszyna: prędkości w jej jednostkach, bez pól, których nie zna."""
        d = self.win.settings.device
        self._loading = True
        self.speed.set_device(d)
        one = d.kind in ("gcc", "grbl", "m2")            # GRBL sam zmniejsza moc przy zwalnianiu
        self.pmin.setVisible(not one)
        self.pow_l.setText(tr("Moc") if one else tr("Moc maks. / min."))
        self._loading = False
        self.refresh()

    def select_layer(self, i):
        if i in self.rows and self.current() != i:
            self.t.selectRow(self.rows.index(i))

    def _load_quick(self):
        i = self.current()
        self.quick.setEnabled(i is not None and i < TOOL_BASE)
        if i is None:
            return
        c = self.doc.layer(i).cuts[0]
        self._loading = True
        for w, val in ((self.mode, c.mode), (self.speed, c.speed), (self.pmax, c.max_power),
                       (self.pmin, c.min_power), (self.interval, c.interval), (self.passes, c.passes)):
            set_value(w, val)
        self.interval.setEnabled(c.mode != "line")
        self._loading = False

    def _quick(self):
        i = self.current()
        if self._loading or i is None:
            return
        self.doc.checkpoint()
        c = self.doc.layer(i).cuts[0]
        c.mode, c.speed = self.mode.key(), self.speed.mm_s()
        c.max_power, c.min_power = self.pmax.value(), self.pmin.value()
        c.interval, c.passes = self.interval.value(), self.passes.value()
        self.win.canvas.doc_changed()

    def _cell(self, r, c):
        if c < 4 or r >= len(self.rows):
            return
        la = self.doc.layer(self.rows[r])
        if c == 4 and la.is_tool:
            return
        self.doc.checkpoint()
        if c == 4:
            la.output = not la.output
        else:
            la.show = not la.show
        self.win.canvas.doc_changed()

    def edit(self):
        i = self.current()
        if i is None or i >= TOOL_BASE:
            return
        img = any(s.kind == "image" and s.layer == i for sh in self.doc.shapes for s, _ in sh.leaves())
        dev = self.win.settings.device
        d = CutEditor(self, self.doc.layer(i), img, dev,
                      self.win.set_default_layer)
        if d.exec():
            self.doc.checkpoint()
            self.doc.layers[i] = d.layer
            self.win.canvas.doc_changed()

    def _move(self, d):
        i = self.current()
        if i is None:
            return
        k = self.rows.index(i)
        if not 0 <= k + d < len(self.rows):
            return
        self.doc.checkpoint()
        o = self.doc.layer_order
        a, b = o.index(i), o.index(self.rows[k + d])
        o[a], o[b] = o[b], o[a]
        self.win.canvas.doc_changed()

    def _copy(self):
        if (i := self.current()) is not None:
            self.clip = copy.deepcopy(self.doc.layer(i).cuts)

    def _paste(self):
        i = self.current()
        if self.clip and i is not None and i < TOOL_BASE:
            self.doc.checkpoint()
            self.doc.layer(i).cuts = copy.deepcopy(self.clip)
            self.win.canvas.doc_changed()

    def _select(self):
        i = self.current()
        self.win.canvas.set_selection([s for s in self.doc.shapes
                                       if any(q.layer == i for q, _ in s.leaves())])


class Palette(QWidget):
    picked = Signal(int)

    def __init__(self):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(4, 2, 4, 2)
        h.setSpacing(2)
        self.b = {}
        for i in [*range(len(PALETTE)), TOOL_BASE, TOOL_BASE + 1]:
            b = QPushButton(f"{i:02d}" if i < TOOL_BASE else f"T{i - TOOL_BASE + 1}")
            c = QColor(layer_color(i))
            fg = "white" if c.lightness() < 140 else "black"
            b.setStyleSheet(f"QPushButton{{background:{c.name()};color:{fg};border:1px solid #777;"
                            f"border-radius:3px;font-size:10px;padding:0}}"
                            f"QPushButton:checked{{border:3px solid #ff9d00}}")
            b.setFixedSize(QSize(25, 23))
            b.setCheckable(True)
            b.setToolTip(tr("Warstwa {i:02d}", i=i) if i < TOOL_BASE
                         else tr("Warstwa pomocnicza - nigdy nie jest wycinana"))
            b.clicked.connect(lambda _, i=i: self.picked.emit(i))
            h.addWidget(b)
            self.b[i] = b
        h.addStretch()
        self.set(0)

    def set(self, i):
        for k, b in self.b.items():
            b.setChecked(k == i)


# ------------------------------------------------------------ biblioteka materiałów
class MaterialPanel(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.file = config_dir() / "materialy.json"
        self.items: list[dict] = []
        try:
            for d in json.loads(self.file.read_text(encoding="utf-8")):
                d["cuts"] = [Cut.from_dict(c) for c in d["cuts"]]
                self.items.append(d)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        v = vbox(self, 4)
        self.t = QTreeWidget()
        self.t.setHeaderLabels([tr("Materiał"), tr("Ustawienia")])
        self.t.itemDoubleClicked.connect(lambda *_: self.apply())
        v.addWidget(self.t, 1)
        v.addWidget(row(button(tr("Zastosuj"), fn=self.apply, tip=tr("Wpisz ustawienia do wybranej warstwy")),
                        button(tr("Dodaj z warstwy..."), fn=self.add), button(tr("Usuń"), fn=self.remove)))
        v.addWidget(row(button(tr("Importuj..."), fn=self.import_, tip=tr("Także ustawienia z programów LightBurn, RDWorks i K40 Whisperer")),
                        button(tr("Eksportuj..."), fn=self.export), stretch=True))
        self.refresh()

    def _dump(self):
        return json.dumps([{**d, "cuts": [asdict(c) for c in d["cuts"]]} for d in self.items],
                          ensure_ascii=False, indent=1)

    def save(self):
        self.file.write_text(self._dump(), encoding="utf-8")
        self.refresh()

    def refresh(self):
        self.t.clear()
        mats: dict[str, QTreeWidgetItem] = {}
        for n, d in sorted(enumerate(self.items),
                           key=lambda t: (t[1]["material"].lower(), t[1]["thickness"], t[1]["desc"])):
            top = mats.get(d["material"])
            if top is None:
                top = mats[d["material"]] = QTreeWidgetItem([d["material"], ""])
                self.t.addTopLevelItem(top)
            c = d["cuts"][0]
            th = f"{d['thickness']:g} mm" if d["thickness"] else tr("bez grubości")
            it = QTreeWidgetItem([f"{th}  {d['desc']}",
                                  f"{MODES[c.mode]}, {self.win.settings.device.speed_text(c.speed)}, "
                                  f"{c.max_power:g} %"])
            it.setData(0, Qt.ItemDataRole.UserRole, n)
            top.addChild(it)
        self.t.expandAll()
        self.t.resizeColumnToContents(0)

    def _cur(self):
        it = self.t.currentItem()
        return it.data(0, Qt.ItemDataRole.UserRole) if it else None

    def apply(self):
        n, i = self._cur(), self.win.layers.current()
        if n is None:
            return
        if i is None or i >= TOOL_BASE:
            warn(self, tr("Najpierw wybierz warstwę w panelu Cięcia / Warstwy."))
            return
        doc = self.win.canvas.doc
        doc.checkpoint()
        doc.layer(i).cuts = copy.deepcopy(self.items[n]["cuts"])
        self.win.canvas.doc_changed()

    def add(self):
        i = self.win.layers.current()
        if i is None or i >= TOOL_BASE:
            warn(self, tr("Najpierw wybierz warstwę w panelu Cięcia / Warstwy."))
            return
        f = Form(self, tr("Dodaj do biblioteki"))
        f.add("m", tr("Materiał"), QLineEdit())
        f.add("t", tr("Grubość (0 = brak)"), Num(3, 0, 500, 2, 1, " mm"))
        f.add("d", tr("Opis"), QLineEdit(tr("Cięcie")))
        if f.ask() and f.val("m").strip():
            self.items.append({"material": f.val("m").strip(), "thickness": f.val("t"),
                               "desc": f.val("d").strip(),
                               "cuts": copy.deepcopy(self.win.canvas.doc.layer(i).cuts)})
            self.save()

    def remove(self):
        n = self._cur()
        if n is not None and ask(self, tr("Biblioteka"), tr("Usunąć zaznaczone ustawienie z biblioteki?"),
                                 tr("Usuń"), danger=True):
            del self.items[n]
            self.save()

    def import_(self):
        fn, _ = QFileDialog.getOpenFileName(self, tr("Importuj bibliotekę"), "",
                                            tr("Biblioteki") + " (*.json *.clb *.lbzip *.lib *.rld k40*.txt)")
        if not fn:
            return
        if not fn.lower().endswith(".json"):
            self.win.lightburn_import([fn])
            return
        try:
            with open(fn, encoding="utf-8") as f:
                new = [{"material": str(d["material"]), "thickness": float(d["thickness"]),
                        "desc": str(d["desc"]), "cuts": [Cut.from_dict(c) for c in d["cuts"]]}
                       for d in json.load(f)]
        except (OSError, ValueError, KeyError, TypeError, SyntaxError) as e:
            warn(self, tr("Nie udało się wczytać biblioteki: {e}", e=e))
            return
        self.items += new
        self.save()
        self.win.say(tr("Dodano ustawień: {a}", a=len(new)))

    def export(self):
        fn, _ = QFileDialog.getSaveFileName(self, tr("Eksportuj bibliotekę"), "materialy.json",
                                            tr("Biblioteka (*.json)"))
        if fn:
            with open(fn, "w", encoding="utf-8") as f:
                f.write(self._dump())


