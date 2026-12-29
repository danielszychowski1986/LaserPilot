"""Okno „Importuj ustawienia z innego programu” (LightBurn, RDWorks, K40 Whisperer): podgląd znalezionych ustawień i przeniesienie wybranych."""
from __future__ import annotations

import copy
import shutil
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QHeaderView, QLabel, QLineEdit,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from ..core.model import DEFAULT_OPT, MODES, Cut
from ..formats import lightburn as lb
from ..formats import others
from ..i18n import tr
from .widgets import button, row, warn

ROLE = Qt.ItemDataRole.UserRole


def cut_text(cuts: list[Cut], dev) -> str:
    out = []
    for c in cuts:
        t = f"{MODES[c.mode]}, {dev.speed_text(c.speed)}, {c.max_power:g} %"
        if c.mode != "line":
            t += tr(", co {v:g} mm", v=c.interval)
        if c.passes > 1:
            t += f", {c.passes}×"
        out.append(t)
    return "  +  ".join(out)


def _key(d: dict):
    return d["material"].strip().lower(), round(float(d["thickness"]), 3), d["desc"].strip().lower()


class LightBurnImport(QDialog):
    def __init__(self, win, files=()):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(tr("Importuj ustawienia z innego programu"))
        self.resize(940, 640)
        self.items: list[lb.Item] = []
        self.paths: set[str] = set()
        v = QVBoxLayout(self)
        self.head = QLabel()
        self.head.setWordWrap(True)
        v.addWidget(self.head)
        self.t = QTreeWidget()
        self.t.setHeaderLabels([tr("Co przenieść"), tr("Ustawienia"), tr("Uwagi")])
        self.t.setWordWrap(True)
        self.t.itemChanged.connect(self._count)
        v.addWidget(self.t, 1)
        self.suffix = QLineEdit()
        self.suffix.setPlaceholderText(tr("np. Ruida"))
        self.suffix.setMaximumWidth(150)
        self.suffix.setToolTip(tr("Biblioteka jest wspólna dla wszystkich maszyn. Dopisek pokaże, "
                                  "dla której maszyny są te ustawienia."))
        self.suffix.editingFinished.connect(self._rebuild)
        self.defaults = QCheckBox(tr("Warstwy z LightBurna ustaw też w nowych projektach"))
        v.addWidget(row(QLabel(tr("Dopisek do nazw materiałów")), self.suffix, self.defaults, stretch=True))
        self.go = button("", fn=self.run)
        v.addWidget(row(button(tr("Dodaj pliki..."), fn=self.add_files,
                               tip="LightBurn: *.clb  *.lbzip  *.lbdev  *.lbprefs  *.lbset  *.lbrn  *.lbrn2  prefs.ini\n"
                                   "RDWorks: Param.lib  *.rld\nK40 Whisperer: k40_whisperer.txt"),
                        button(tr("Zaznacz wszystko"), fn=lambda: self._all(True)),
                        button(tr("Odznacz wszystko"), fn=lambda: self._all(False)), self.go, button(tr("Zamknij"), fn=self.accept), stretch=True))
        self.summary = ""
        self.load(lb.find_local() + others.find_local() if not files else files)

    # ------------------------------------------------------------ pliki
    def add_files(self):
        fns, _ = QFileDialog.getOpenFileNames(
            self, tr("Dodaj pliki z ustawieniami"), self.win.settings.ui.get("dir", ""), ";;".join((
                tr("Pliki z ustawieniami") + " (*.clb *.lbzip *.lbdev *.lbprefs *.lbset *.lbrn *.lbrn2 prefs*.ini *.lib *.rld *.txt)",
                "LightBurn (*.clb *.lbzip *.lbdev *.lbprefs *.lbset *.lbrn *.lbrn2 prefs*.ini)",
                "RDWorks (*.lib *.rld)", "K40 Whisperer (*.txt)")))
        if fns:
            self.load(fns)

    def load(self, files):
        bad = []
        for f in files:
            p = str(Path(f).resolve())
            if p in self.paths:
                continue
            try:
                self.items += lb.read(p)
                self.paths.add(p)
            except (OSError, ValueError) as e:
                bad.append(f"{Path(p).name}: {e}")
        self.summary = ""
        self._rebuild()
        if bad:
            warn(self, tr("Nie udało się wczytać:\n{a}", a="\n".join(bad)))

    # ------------------------------------------------------------ podgląd
    def _entry(self, it) -> dict:
        """Wpis do biblioteki materiałów."""
        if it.kind == "material":
            d = {**it.data}
        else:
            la = it.data.layer
            project = it.source.lower().endswith((".lbrn", ".lbrn2"))
            d = {"material": Path(it.source).stem if project else tr("Warstwy z LightBurna"),
                 "thickness": 0.0, "desc": f"C{la.index:02d} {la.name}".strip(), "cuts": la.cuts}
        if s := self.suffix.text().strip():
            d["material"] += f" ({s})"
        return d

    def _state(self, it) -> tuple[str, str]:
        """new | change | same | off oraz wyjaśnienie dla użytkownika."""
        win, dev = self.win, self.win.settings.device
        if it.kind in ("material", "layer"):
            d = self._entry(it)
            mine = [x for x in win.materials.items if _key(x) == _key(d)]
            if any(x["cuts"] == d["cuts"] for x in mine):
                return "same", tr("już masz w bibliotece")
            return ("change", tr("zastąpi Twoje ustawienie")) if mine else ("new", "")
        if it.kind == "device":
            if not it.data.kind:
                return "off", ""
            if win.machine.is_connected:
                return "off", tr("rozłącz się, aby zmienić maszyny")
            old = self._same_device(it.data)
            if old is None:
                return "new", ""
            return ("same", tr("już masz tę maszynę")) if self._merged(old, it.data) == old \
                else ("change", tr("zaktualizuje profil maszyny"))
        if it.kind == "setting":
            k, val = it.data
            if k in ("jog", "step") and not dev.can("motion"):
                return "off", tr("wybrana maszyna nie ma ruchu z programu")
            return ("same", tr("już tak jest")) if self._current(k) == val else ("change", tr(
                "teraz: {a}", a=self._show(k, self._current(k))))
        return "off", ""

    def _same_device(self, d):
        return next((x for x in self.win.settings.devices
                     if x.name.strip().lower() == d.name.strip().lower() and x.kind == d.kind), None)

    @staticmethod
    def _merged(old, new):
        d = copy.deepcopy(old)
        for k in ("width", "height", "origin_right", "origin_front"):
            setattr(d, k, getattr(new, k))
        if new.scan_offsets:
            d.scan_offsets = new.scan_offsets
        if new.kind == "m2":
            for k in ("board", "m2_power", "m2_scale_x", "m2_scale_y"):
                setattr(d, k, getattr(new, k))
        return d

    def _current(self, k):
        ui = self.win.settings.ui
        if k == "optimize":
            return {n: x for n, x in {**DEFAULT_OPT, **ui.get(k, {})}.items() if n not in ("chain", "tolerance")}
        if k == "jog":
            return self.win.settings.device.jog_speed
        if k == "step":
            return self.win.move_panel.dist.value()
        return ui.get(k, {"grid": 10, "snap": 1, "font": "Arial"}[k])

    @staticmethod
    def _show(k, val) -> str:
        if k == "optimize":
            names = {"inner_first": tr("najpierw wewnętrzne"), "reduce_travel": tr("krótkie przejazdy"),
                     "best_start": tr("najlepszy punkt startu"), "remove_overlaps": tr("bez nakładających się linii"),
                     "by_priority": tr("priorytet warstw")}
            return ", ".join(t for n, t in names.items() if val.get(n)) or tr("wyłączona")
        return str(val) if k == "font" else f"{val:g}" + (" mm/s" if k == "jog" else " mm")

    def _checks(self) -> dict[int, bool]:
        return {n.data(0, ROLE): n.checkState(0) == Qt.CheckState.Checked for n in self._leaves()
                if n.flags() & Qt.ItemFlag.ItemIsUserCheckable}

    def _all(self, on: bool):
        for n in self._leaves():
            if n.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                n.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def _leaves(self):
        def walk(n):
            if n.data(0, ROLE) is not None:
                yield n
            for i in range(n.childCount()):
                yield from walk(n.child(i))
        yield from walk(self.t.invisibleRootItem())

    def _rebuild(self):
        old, dev = self._checks(), self.win.settings.device
        self.t.blockSignals(True)
        self.t.clear()
        grey, amber = QBrush(QColor("#8a8f98")), QBrush(QColor("#c77700"))
        groups: dict[str, QTreeWidgetItem] = {}

        def group(key, title, parent=None, check=True):
            if key not in groups:
                g = groups[key] = QTreeWidgetItem([title, "", ""])
                (parent.addChild if parent else self.t.addTopLevelItem)(g)
                if check:
                    g.setFlags(g.flags() | Qt.ItemFlag.ItemIsAutoTristate | Qt.ItemFlag.ItemIsUserCheckable)
                g.setExpanded(True)
            return groups[key]

        order = {"material": 0, "layer": 1, "device": 2, "setting": 3, "params": 4, "info": 5}
        self.library = False
        for i, it in sorted(enumerate(self.items), key=lambda t: order[t[1].kind]):
            st, why = self._state(it)
            notes = [why] * bool(why) + [tr("nie przeniesiono: {a}", a="; ".join(it.notes))] * bool(
                it.notes and it.kind != "device") + (it.notes if it.kind == "device" else [])
            if it.kind in ("material", "layer"):
                self.library |= it.kind == "material"
                d = self._entry(it)
                top = group("lib", tr("Materiały")) if it.kind == "material" else group("layers", tr("Warstwy"))
                g = group((it.kind, d["material"]), d["material"], top)
                th = f"{d['thickness']:g} mm  " if d["thickness"] else ""
                n = QTreeWidgetItem([th + d["desc"], cut_text(d["cuts"], dev), ""])
                g.addChild(n)
            elif it.kind == "device":
                d = it.data
                n = QTreeWidgetItem([d.name, f"{d.width:g} × {d.height:g} mm", ""])
                group("dev", tr("Maszyny")).addChild(n)
            elif it.kind == "setting":
                k, val = it.data
                n = QTreeWidgetItem([{"grid": tr("Siatka na ekranie"), "snap": tr("Krok przyciągania"),
                                      "jog": tr("Prędkość ruchu ręcznego"), "step": tr("Krok ruchu ręcznego"), "font": tr("Czcionka"),
                                      "optimize": tr("Optymalizacja cięcia")}[k], self._show(k, val), ""])
                group("set", tr("Ustawienia programu")).addChild(n)
            elif it.kind == "params":
                g = group("par", tr("Parametry sterownika"), check=False)
                q = QTreeWidgetItem([it.source, tr("{a} do porównania ze sterownikiem", a=len(it.data["values"])),
                                     tr("Połącz się i wybierz Laser → Parametry sterownika → Wczytaj kopię")])
                g.addChild(q)
                continue
            else:
                q = QTreeWidgetItem([str(it.data)])
                self.t.addTopLevelItem(q)
                q.setFirstColumnSpanned(True)
                q.setForeground(0, grey)
                continue
            n.setText(2, "; ".join(notes))
            n.setToolTip(2, "\n".join(notes))
            n.setToolTip(1, n.text(1))
            n.setData(0, ROLE, i)
            if st in ("off", "same"):
                n.setFlags(n.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                for c in range(3):
                    n.setForeground(c, grey)
            else:
                n.setFlags(n.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                on = old.get(i, True)
                n.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
                if notes:
                    n.setForeground(2, amber)
        for g in groups.values():                     # grupa bez niczego do zaznaczenia nie ma pola wyboru
            if not any(x.flags() & Qt.ItemFlag.ItemIsUserCheckable and x.data(0, ROLE) is not None
                       for x in self._under(g)):
                g.setFlags(g.flags() & ~(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate))
                g.setData(0, Qt.ItemDataRole.CheckStateRole, None)
        h = self.t.header()
        h.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for c, w in ((0, 330), (1, 270)):
            self.t.setColumnWidth(c, w)
        self.t.blockSignals(False)
        self.defaults.setVisible(any(self._is_default(it) for it in self.items))
        self._text()
        self._count()

    def _under(self, n):
        for i in range(n.childCount()):
            yield n.child(i)
            yield from self._under(n.child(i))

    @staticmethod
    def _is_default(it) -> bool:
        return it.kind == "layer" and not it.data.image and not it.source.lower().endswith((".lbrn", ".lbrn2"))

    def _text(self):
        if self.summary:
            t = "<b>" + self.summary + "</b>"
        elif self.paths:
            t = tr("Wczytano: {a}. Te pliki pozostają bez zmian. Pozycje na szaro już masz albo "
                   "nie da się ich przenieść.", a=", ".join(sorted(Path(p).name for p in self.paths)))
        else:
            t = tr("Na tym komputerze nie ma ustawień LightBurna, RDWorks ani K40 Whisperer. Przenieś pliki z komputera, "
                   "na którym ten program działa, i kliknij „Dodaj pliki”.")
        if not self.library and not self.summary:
            t += "<br>" + tr("<b>Nie ma tu biblioteki materiałów.</b> LightBurn: zapisz ją z okna biblioteki (plik .clb) "
                             "albo wyeksportuj pakiet (.lbzip), możesz też dodać projekt .lbrn. RDWorks: dodaj plik Param.lib "
                             "z folderu programu albo projekt .rld. K40 Whisperer: k40_whisperer.txt z Twojego folderu "
                             "użytkownika.")
        self.head.setText(t)

    def _count(self, *_):
        n = sum(self._checks().values())
        self.go.setText(tr("Importuj zaznaczone ({n})", n=n))
        self.go.setEnabled(n > 0)

    # ------------------------------------------------------------ przeniesienie
    def run(self):
        win, st = self.win, self.win.settings
        todo = [self.items[i] for i, on in self._checks().items() if on]
        lib, mine, n = win.materials, list(win.materials.items), Counter()
        for it in todo:
            state = self._state(it)[0]
            if state in ("same", "off"):                 # powtórzone w kilku plikach
                continue
            if it.kind in ("material", "layer"):
                d = copy.deepcopy(self._entry(it))
                old = next((x for x in mine if _key(x) == _key(d)), None)
                if old is not None and any(x is old for x in lib.items):
                    lib.items[next(i for i, x in enumerate(lib.items) if x is old)] = d
                else:
                    lib.items.append(d)
                n["lib"] += 1
                if self.defaults.isChecked() and self._is_default(it):
                    la = it.data.layer
                    st.ui.setdefault("layers", {})[str(la.index)] = asdict(la)
            elif it.kind == "device":
                old = self._same_device(it.data)
                if old is None:
                    st.devices.append(copy.deepcopy(it.data))
                else:
                    st.devices[st.devices.index(old)] = self._merged(old, it.data)
                n["dev"] += 1
            else:
                k, val = it.data
                if k == "jog":
                    st.device.jog_speed = val
                elif k == "step":
                    win.move_panel.dist.setValue(val)
                else:
                    st.ui[k] = val
                n["set"] += 1
        try:
            if n["lib"]:
                if lib.file.is_file():
                    shutil.copyfile(lib.file, lib.file.with_name("materialy-przed-importem.json"))
                lib.save()
            st.save()
        except OSError as e:
            warn(self, tr("Nie udało się zapisać ustawień: {e}", e=e))
        win.settings_imported(bool(n["dev"]))
        self.summary = tr("Gotowe. Materiały i warstwy w bibliotece: {a}, maszyny: {b}, ustawienia programu: {c}.",
                       a=n["lib"], b=n["dev"], c=n["set"])
        win.say(self.summary)
        self._rebuild()
