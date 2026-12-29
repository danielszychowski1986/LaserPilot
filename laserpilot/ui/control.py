"""Panele sterowania maszyną: Laser, Ruch, Konsola, pliki w sterowniku, parametry."""
from __future__ import annotations

import json
import math
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QProgressBar, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from ..grbl.params import PARAMS as GRBL_PARAMS
from ..i18n import tr
from ..ruida.params import INFO, PARAMS
from . import theme
from .widgets import Combo, Dots, Form, Num, ask, button, grid, on_change, row, tool, vbox, warn

START_FROM = {"absolute": tr("Współrzędne bezwzględne"), "current": tr("Bieżąca pozycja"),
              "origin": tr("Punkt użytkownika (Origin)")}


class LaserPanel(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        v = vbox(self, 6)
        self.dev = Combo([])
        self.dev.setMinimumWidth(150)
        self.dev.currentIndexChanged.connect(win.select_device)
        self.conn = button(tr("Połącz"), fn=win.toggle_connection)
        r = row(self.dev, self.conn)
        r.layout().setStretch(0, 1)
        v.addWidget(r)
        self.state = QLabel(tr("Rozłączony"))
        self.state.setWordWrap(True)
        self.state.setStyleSheet("font-weight:600;padding:4px;border-radius:4px;color:#1c2530;background:#e4e7eb")
        v.addWidget(self.state)
        g = QWidget()
        q = grid(g, 0)
        self.start = button(tr("Start"), "start", win.start_job, tr("Wyślij i uruchom (Alt+S)"))
        self.pause = button(tr("Pauza"), "pause", win.pause_job, tr("Wstrzymaj / wznów (Alt+Pauza)"))
        self.stop = button("STOP", "stop", win.stop_job, tr("Natychmiast zatrzymaj (Ctrl+Pauza)"))
        self.stop.setStyleSheet("QPushButton{font-weight:700;color:#e03030}")
        self.frame = button(tr("Ramka"), "frame", lambda: win.frame_job(False),
                            tr("Objedź prostokąt wokół projektu z wyłączonym laserem"))
        self.hull = button(tr("Obrys"), "hull", lambda: win.frame_job(True),
                           tr("Objedź obrys (gumkę) wokół projektu z wyłączonym laserem"))
        self.send = button(tr("Wyślij plik..."), "send", win.send_file, tr("Zapisz zadanie w pamięci sterownika"))
        self.save = button(tr("Zapisz RD..."), "save", win.save_rd, tr("Zapisz zadanie do pliku na pendrive"))
        self.files = button(tr("Pliki sterownika..."), "open", win.controller_files)
        for i, b in enumerate((self.start, self.pause, self.stop)):
            b.setMinimumHeight(38)
            q.addWidget(b, 0, i)
        for i, b in enumerate((self.frame, self.hull, button(tr("Podgląd"), "preview", win.preview))):
            q.addWidget(b, 1, i)
        for i, b in enumerate((self.send, self.save, self.files)):
            q.addWidget(b, 2, i)
        v.addWidget(g)
        self.bar = QProgressBar()
        self.bar.setTextVisible(True)
        self.bar.hide()
        v.addWidget(self.bar)
        f = QFormLayout()
        self.start_from = Combo(START_FROM)
        self.dots = Dots((0, 0))
        f.addRow(tr("Zacznij od"), self.start_from)
        self.dots_l = QLabel(tr("Początek zadania"))
        f.addRow(self.dots_l, self.dots)
        v.addLayout(f)
        self.only_sel = QCheckBox(tr("Wykonaj tylko zaznaczone"))
        self.sel_origin = QCheckBox(tr("Początek zadania z zaznaczenia"))
        self.sel_origin.setToolTip(tr("Punkt początku liczony od zaznaczonych kształtów, a nie od "
                                   "całego projektu"))
        v.addWidget(self.only_sel)
        v.addWidget(self.sel_origin)
        v.addWidget(row(button(tr("Optymalizacja..."), fn=win.optimize_dialog),
                        button(tr("Urządzenia..."), "settings", win.device_dialog), stretch=True))
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setStyleSheet(f"color:{theme.cur['warn']}")
        v.addWidget(self.info)
        v.addStretch()
        on_change(self.start_from, self._mode)
        self.dots.changed.connect(lambda *_: self._mode())
        self.only_sel.toggled.connect(self.sel_origin.setEnabled)
        self.sel_origin.setEnabled(False)

    def _mode(self):
        d = self.win.canvas.doc
        d.start_from, d.job_origin = self.start_from.key(), self.dots.value
        self._vis()
        self.win.canvas.update()

    def _vis(self):
        on = self.start_from.key() != "absolute"
        self.dots.setEnabled(on)
        self.dots_l.setEnabled(on)

    def load_doc(self, d):
        self.start_from.set(d.start_from)
        self.dots.set(d.job_origin)
        self._vis()

    def load_devices(self, s):
        self.dev.blockSignals(True)
        self.dev.clear()
        for i, d in enumerate(s.devices):
            self.dev.addItem(d.name, i)
        self.dev.setCurrentIndex(s.current)
        self.dev.blockSignals(False)
        d = s.device
        self.info.setText(tr("Zadanie trafia do pamięci maszyny. Uruchamiasz i zatrzymujesz je klawiszem "
                             "Start/Stop na jej panelu.") if d.kind == "gcc" else
                          "\n".join(self._info(d)))
        self.start.setText(tr("Wyślij") if d.kind == "gcc" else tr("Start"))
        self.start.setToolTip(tr("Wyślij zadanie do pamięci maszyny (Alt+S)") if d.kind == "gcc"
                              else tr("Wyślij i uruchom (Alt+S)"))
        self.stop.setToolTip(tr("Przerwij wysyłanie. Pracującą maszynę zatrzymasz tylko z jej panelu.")
                             if d.kind == "gcc" else tr("Natychmiast zatrzymaj (Ctrl+Pauza)"))
        self.save.setText({"gcc": tr("Zapisz PRN..."), "grbl": tr("Zapisz G-code..."),
                           "m2": tr("Zapisz EGV...")}.get(d.kind, tr("Zapisz RD...")))
        self.set_connected(self.win.machine.is_connected)

    @staticmethod
    def _info(d) -> list[str]:
        out = [tr("Obrotnica włączona (oś {a})", a=d.rotary_axis.upper())] if d.rotary else []
        if d.kind == "m2" and d.m2_power == "knob":
            out.append(tr("Moc ustawiasz pokrętłem lub przyciskami na maszynie."))
        if d.kind in ("grbl", "m2"):
            out.append(tr("Zadanie płynie z komputera przez cały czas pracy. Nie zamykaj programu i nie odłączaj "
                          "kabla."))
            if d.kind == "grbl" and not d.grbl_home:
                out.append(tr("Maszyna nie ma bazowania: zero jest tam, gdzie stała głowica przy włączeniu lub połączeniu."))
        return out

    def set_connected(self, on, busy=False):
        self.conn.setText(tr("Rozłącz") if on else tr("Połącz"))
        self.dev.setEnabled(not on)
        d = self.win.settings.device
        for b, need in ((self.start, ""), (self.stop, ""), (self.frame, ""), (self.hull, ""),
                        (self.pause, "control"), (self.send, "files"), (self.files, "files")):
            b.setEnabled(on and (not need or d.can(need)))

    def set_state(self, text, color="#e4e7eb"):
        self.state.setText(text)
        self.state.setStyleSheet(f"font-weight:600;padding:4px;border-radius:4px;color:#1c2530;"
                                 f"background:{color}")


class HeadPos(QWidget):
    """Położenie głowicy dużymi cyframi na pasku stanu, widoczne zawsze."""

    def __init__(self):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 0, 12, 0)
        h.setSpacing(10)
        self.cap = QLabel(tr("Głowica"))
        h.addWidget(self.cap)
        f = QFont("Consolas", 17)
        f.setBold(True)
        self.axes = {}
        for k in "xyz":
            q = QLabel()
            q.setFont(f)
            q.setMinimumWidth(q.fontMetrics().horizontalAdvance("X 1234.56"))
            self.axes[k] = q
            h.addWidget(q)
        self.setToolTip(tr("Położenie głowicy od zera maszyny w milimetrach, odczytane ze sterownika. Zmienia się przy "
                           "ruchu z panelu maszyny i z komputera. Głowicy przesuniętej ręką sterownik nie widzi."))
        self.show_pos(None)

    def set_device(self, d):
        self.setVisible(d.can("motion"))
        self.axes["z"].setVisible(d.has_z)
        self.show_pos(None)

    def show_pos(self, st):
        for k, q in self.axes.items():
            q.setText(f"{k.upper()} {st[k]:.2f}" if st and k in st else f"{k.upper()} —")
            q.setEnabled(bool(st))


class MovePanel(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        v = vbox(self, 6)
        self.pos = QLabel("X —   Y —")
        f = QFont("Consolas", 12)
        f.setBold(True)
        self.pos.setFont(f)
        v.addWidget(self.pos)
        g = QWidget()
        q = grid(g, 0)
        for ic, r, c, dx, dy, t in (
                ("ul", 0, 0, -1, -1, tr("Lewo-tył")), ("up", 0, 1, 0, -1, tr("Do tyłu")),
                ("ur", 0, 2, 1, -1, tr("Prawo-tył")), ("lt", 1, 0, -1, 0, tr("W lewo")),
                ("rt", 1, 2, 1, 0, tr("W prawo")), ("dl", 2, 0, -1, 1, tr("Lewo-przód")),
                ("down", 2, 1, 0, 1, tr("Do przodu")), ("dr", 2, 2, 1, 1, tr("Prawo-przód"))):
            b = button("", ic, lambda dx=dx, dy=dy: self.jog(dx, dy), t, size=22)
            b.setAccessibleName(t)
            b.setFixedSize(46, 38)
            q.addWidget(b, r, c)
        h = button("", "home", self.home, tr("Bazowanie XY (Home)"), size=22)
        h.setAccessibleName(tr("Bazowanie"))
        h.setFixedSize(46, 38)
        q.addWidget(h, 1, 1)
        self.zu = button("Z+", fn=lambda: self.jog_z(1), tip=tr("Oś Z w górę"))
        self.zd = button("Z-", fn=lambda: self.jog_z(-1), tip=tr("Oś Z w dół"))
        self.zf = button("AF", fn=self.focus, tip=tr("Autofokus (jeśli maszyna go ma)"))
        for i, b in enumerate((self.zu, self.zf, self.zd)):
            b.setFixedSize(46, 38)
            q.addWidget(b, i, 4)
        q.setColumnMinimumWidth(3, 12)
        q.setColumnStretch(5, 1)
        v.addWidget(g)
        fo = QFormLayout()
        self.dist = Num(10, 0.01, 1000, 2, 1, " mm")
        self.speed = Num(100, 1, 1000, 0, 10, " mm/s")
        self.dist.valueChanged.connect(self._store)
        self.speed.valueChanged.connect(self._store)
        presets = row(self.dist, *[button(str(d), fn=lambda d=d: self.dist.setValue(d))
                                   for d in (0.1, 1, 10, 50)])
        for b in presets.findChildren(type(self.zu)):
            b.setMaximumWidth(34)
        fo.addRow(tr("Krok"), presets)
        fo.addRow(tr("Prędkość"), self.speed)
        self.form = fo
        self.gx, self.gy = Num(0, 0, 9999, 2, 1), Num(0, 0, 9999, 2, 1)
        fo.addRow(tr("Idź do X / Y"), row(self.gx, self.gy, button(tr("Idź"), fn=self.go)))
        v.addLayout(fo)
        self.unl = button(tr("Odblokuj"), fn=self.unlock)
        self.org = button(tr("Ustaw Origin"), fn=self.origin)
        v.addWidget(row(self.org, button(tr("Do środka stołu"), fn=self.center), self.unl, stretch=True))
        self.saved = QListWidget()
        self.saved.setMaximumHeight(90)
        self.saved.itemDoubleClicked.connect(lambda *_: self.go_saved())
        v.addWidget(QLabel(tr("Zapisane pozycje")))
        v.addWidget(self.saved)
        v.addWidget(row(button(tr("Zapisz bieżącą..."), fn=self.save_pos), button(tr("Idź"), fn=self.go_saved),
                        button(tr("Usuń"), fn=self.del_saved), stretch=True))
        v.addStretch()
        self.load()

    @property
    def d(self):
        return self.win.settings.device

    def load(self):
        self.speed.set(self.d.jog_speed)
        live = self.d.can("motion")
        self.setEnabled(live)
        self.pos.setText("X —   Y —" if live else tr("Głowicę GCC przesuwasz\nz panelu maszyny"))
        grbl, m2 = self.d.kind == "grbl", self.d.kind == "m2"
        self.form.setRowVisible(self.speed, not m2)          # M2 przesuwa głowicę zawsze z tą samą prędkością
        for b in (self.zu, self.zd, self.zf):
            b.setVisible(self.d.has_z and not (grbl and b is self.zf))
        self.unl.setVisible(grbl or m2)
        self.unl.setText(tr("Zwolnij silniki") if m2 else tr("Odblokuj"))
        self.unl.setToolTip(tr("Puszcza silniki, żeby głowicę dało się przesunąć ręką. Potem uruchom zadanie od bieżącej "
                               "pozycji albo zbazuj głowicę.") if m2 else
                            tr("Zdejmij blokadę po alarmie bez bazowania ($X)"))
        self.org.setToolTip(tr("Zapamiętaj bieżącą pozycję jako punkt użytkownika.") if self.d.soft_origin else tr(
            "Zapamiętaj bieżącą pozycję jako punkt użytkownika. Działa przez sieć; przy USB użyj klawisza "
            "Origin na panelu maszyny."))
        self.saved.clear()
        for n, x, y in self.win.settings.ui.get("positions", []):
            it = QListWidgetItem(f"{n}   (X {x:g}, Y {y:g})")
            it.setData(Qt.ItemDataRole.UserRole, (x, y))
            self.saved.addItem(it)

    def _store(self):
        self.d.jog_speed = self.speed.value()

    def _free(self) -> bool:
        """Ruch ręczny tylko, gdy sterownik jest wolny."""
        m = self.win.machine
        if not m.is_connected:
            self.win.say(tr("Brak połączenia ze sterownikiem."))
            return False
        if m.last.get("running") or m.last.get("paused"):
            self.win.say(tr("Trwa zadanie - ruch ręczny jest zablokowany."))
            return False
        return True

    def jog(self, sx, sy):
        if not self._free():
            return
        k = self.dist.value()
        dx, dy = self.d.dir_to_machine(sx * k, sy * k)
        last = self.win.machine.last
        if "x" in last and not last.get("moving") and self.d.bounded:      # nie wyjeżdżaj poza stół
            dx = min(max(dx, -last["x"]), self.d.width - last["x"])
            dy = min(max(dy, -last["y"]), self.d.height - last["y"])
        if abs(dx) < 0.001 and abs(dy) < 0.001:
            self.win.say(tr("Głowica jest już na krawędzi pola roboczego."))
            return
        self.win.machine.jog(dx, dy, self.speed.value())

    def jog_z(self, s):
        if self._free():
            self.win.machine.jog_z(self.dist.value() * s * (-1 if self.d.z_invert else 1), self.d.z_speed)

    def focus(self):
        from ..ruida import protocol as p
        if self._free() and ask(self, tr("Autofokus"), tr("Uruchomić autofokus? Oś Z zacznie się poruszać.")):
            self.win.machine.send(tr("Autofokus"), p.FOCUS_Z)

    def home(self):
        if self._free():
            self.win.machine.home()

    def unlock(self):
        if self.d.kind == "m2":
            if self._free():
                self.win.machine.unlock(tr("Silniki zwolnione. Głowicę możesz przesunąć ręką."))
            return
        if self._free() and ask(self, tr("Odblokuj"), tr(
                "Po alarmie maszyna mogła zgubić pozycję. Odblokować ją bez bazowania? Jeśli maszyna ma krańcówki, "
                "lepiej ją zbazuj."), tr("Odblokuj")):
            self.win.machine.unlock()

    def go(self):
        self.goto(self.gx.value(), self.gy.value())

    def goto(self, x, y):
        """Pozycja w układzie maszyny."""
        if not self._free():
            return
        if not (0 <= x <= self.d.width and 0 <= y <= self.d.height):
            self.win.say(tr("Punkt leży poza polem roboczym."))
            return
        self.win.machine.goto(x, y, self.speed.value())

    def center(self):
        self.goto(self.d.width / 2, self.d.height / 2)

    def origin(self):
        if self._free():
            last = self.win.machine.last
            if self.d.soft_origin:
                if "x" not in last or last["moving"] or last["alarm"]:
                    self.win.say(tr("Nieznana pozycja głowicy."))
                    return
                self.d.grbl_origin = [last["x"], last["y"]]
                self.win.settings.save()
                self.win.say(tr("Punkt użytkownika: X {a:.2f}, Y {b:.2f}", a=last["x"], b=last["y"]))
                return
            if self.d.link not in ("udp", "sim"):
                warn(self, tr("Ten punkt można ustawić z komputera tylko przy połączeniu sieciowym "
                           "(UDP). Przy USB użyj klawisza Origin na panelu maszyny."))
                return
            self.win.machine.set_origin()

    def save_pos(self):
        last = self.win.machine.last
        if "x" not in last:
            self.win.say(tr("Nieznana pozycja głowicy."))
            return
        f = Form(self, tr("Zapisz pozycję"))
        f.add("n", tr("Nazwa"), QLineEdit(tr("Pozycja {a}", a=self.saved.count() + 1)))
        if f.ask():
            self.win.settings.ui.setdefault("positions", []).append([f.val("n"), last["x"], last["y"]])
            self.win.settings.save()
            self.load()

    def go_saved(self):
        if it := self.saved.currentItem():
            self.goto(*it.data(Qt.ItemDataRole.UserRole))

    def del_saved(self):
        r = self.saved.currentRow()
        if r >= 0:
            del self.win.settings.ui["positions"][r]
            self.win.settings.save()
            self.load()

    def show_pos(self, st):
        if "x" not in st:
            self.pos.setText("X —   Y —")
            return
        z = f"   Z {st['z']:8.2f}" if "z" in st else ""
        self.pos.setText(f"X {st['x']:8.2f}   Y {st['y']:8.2f}{z}")


class Console(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        v = vbox(self, 4)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setMaximumBlockCount(2000)
        self.out.setFont(QFont("Consolas", 9))
        v.addWidget(self.out, 1)
        self.raw_on = QCheckBox(tr("Surowe polecenia"))
        self.raw_on.setToolTip(tr("Dla zaawansowanych: bajty wysyłane są wprost do sterownika"))
        self.raw = QLineEdit()
        self.raw.setEnabled(False)
        self.raw.returnPressed.connect(self._raw)
        self.raw_on.toggled.connect(self.raw.setEnabled)
        r = row(self.raw_on, self.raw, button(tr("Wyczyść"), fn=self.out.clear))
        r.layout().setStretch(1, 1)
        v.addWidget(r)

    def add(self, text):
        self.out.appendPlainText(f"{time.strftime('%H:%M:%S')}  {text}")

    def device_changed(self):
        for w in (self.raw_on, self.raw):                  # płytce M2 obcy bajt przestawiłby głowicę bez wiedzy programu
            w.setVisible(self.win.settings.device.kind != "m2")
        self.raw.setPlaceholderText(tr("np. $$ (ustawienia) albo $I (wersja)") if self.win.settings.device.kind == "grbl"
                                    else tr("np. DA 00 04 00 (odczyt stanu)"))

    def _raw(self):
        if self.win.settings.device.kind == "grbl":
            t = self.raw.text().strip()
            if self.win.machine.busy:                  # polecenie czekałoby w kolejce do końca zadania
                self.add(tr("Sterownik jest zajęty."))
            elif t:
                self.add("-> " + t)
                self.win.machine.raw(t)
                self.raw.clear()
            return
        try:
            b = bytes.fromhex(self.raw.text())
        except ValueError:
            self.add(tr("Podaj bajty szesnastkowo, np. DA 00 04 00"))
            return
        if b:
            self.add("-> " + b.hex(" ").upper())
            self.win.machine.raw(b)
            self.raw.clear()


class FilesDialog(QDialog):
    """Pliki zapisane w pamięci sterownika."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(tr("Pliki w sterowniku"))
        self.resize(380, 360)
        v = QVBoxLayout(self)
        self.l = QListWidget()
        v.addWidget(self.l)
        v.addWidget(row(button(tr("Odśwież"), fn=self.reload), button(tr("Uruchom"), "start", self.run),
                        button(tr("Usuń"), "delete", self.delete), stretch=True))
        self.info = QLabel(tr("Odczytuję..."))
        v.addWidget(self.info)
        win.machine.result.connect(self._result)
        self.reload()

    def reload(self):
        self.info.setText(tr("Odczytuję..."))
        self.win.machine.files()

    def _result(self, kind, data):
        if kind == "files":
            self.l.clear()
            for n, name in data:
                it = QListWidgetItem(f"{n}.  {name}")
                it.setData(Qt.ItemDataRole.UserRole, (n, name))
                self.l.addItem(it)
            self.info.setText(tr("Plików: {a}", a=len(data)))

    def _cur(self):
        it = self.l.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def run(self):
        if (c := self._cur()) and ask(self, tr("Uruchom plik"), tr("Uruchomić plik {a}? Laser zacznie "
                                                               "pracować.", a=c[1]), tr("Uruchom"), danger=True):
            self.win.machine.run_file(c[0])

    def delete(self):
        if (c := self._cur()) and ask(self, tr("Usuń plik"), tr("Trwale usunąć plik {a} z pamięci "
                                                            "sterownika? Nie da się tego cofnąć.", a=c[1]), tr("Usuń"), danger=True):
            self.win.machine.delete_file(*c)


def _fmt(q, raw: int) -> str:
    if q.unit == "raw":
        return str(raw)
    t = f"{q.to_ui(raw):.3f}".rstrip("0").rstrip(".")
    return t or "0"


class ParamsDialog(QDialog):
    """Parametry maszyny: odczyt, kopia do pliku, zapis zmienionych wartości."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(tr("Parametry sterownika"))
        self.resize(640, 620)
        self.raw: dict[int, int] = {}
        v = QVBoxLayout(self)
        la = QLabel(tr("Błędna wartość może unieruchomić maszynę. Zanim cokolwiek zmienisz, zapisz "
                    "kopię. Zmienione pola są podświetlone."))
        la.setWordWrap(True)
        v.addWidget(la)
        self.t = QTableWidget(0, 4)
        self.t.setHorizontalHeaderLabels([tr("Grupa"), tr("Parametr"), tr("Wartość"), tr("Jednostka")])
        self.t.verticalHeader().hide()
        self.t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.t.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.t)
        self.unlock = QCheckBox(tr("Pozwól edytować"))
        self.unlock.toggled.connect(self._fill)
        self.w = button(tr("Zapisz do sterownika..."), fn=self.write)
        self.w.setEnabled(False)
        self.unlock.toggled.connect(self.w.setEnabled)
        v.addWidget(row(button(tr("Odczytaj"), fn=self.read), button(tr("Zapisz kopię..."), fn=self.backup),
                        button(tr("Wczytaj kopię..."), fn=self.restore), self.unlock, self.w, stretch=True))
        self.grbl = win.settings.device.kind == "grbl"
        self.params = GRBL_PARAMS if self.grbl else PARAMS
        self.all = self.params if self.grbl else PARAMS + INFO
        win.machine.result.connect(self._result)
        self.t.itemChanged.connect(self._mark)
        self._busy = False
        self.edits: dict[int, int] = {}
        self.read()

    def read(self):
        self.win.machine.read_params(self.all)

    def _result(self, kind, data):
        if kind == "params":
            self.raw = data
            self.edits = {}
            self._fill()

    def _fill(self, *_):
        self._busy = True
        rows = [q for q in self.all if self.raw.get(q.addr) is not None]
        self.rows = rows
        self.t.setRowCount(len(rows))
        for r, q in enumerate(rows):
            val = self.edits.get(q.addr, self.raw[q.addr])
            for c, text in enumerate((q.group, q.name, _fmt(q, val), "" if q.unit == "raw" else q.unit)):
                it = QTableWidgetItem(text)
                it.setToolTip(f"${q.addr}" if self.grbl else
                              tr("adres 0x{a:04X}, wartość surowa {b}", a=q.addr, b=self.raw[q.addr]))
                if c != 2 or not self.unlock.isChecked() or q in INFO:
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if c == 2 and q.addr in self.edits:
                    it.setBackground(Qt.GlobalColor.yellow)
                    it.setForeground(Qt.GlobalColor.black)
                self.t.setItem(r, c, it)
        self._busy = False

    def _mark(self, it):
        if self._busy or it.column() != 2:
            return
        q = self.rows[it.row()]
        try:
            val = q.to_raw(float(it.text().replace(",", ".")))
            if not 0 <= val < 2 ** 35 or not math.isfinite(val):
                raise ValueError
        except ValueError:
            val = self.raw[q.addr]
        # wartość odczytana i niezmieniona nie może się "zmienić" przez zaokrąglenie wyświetlania
        if _fmt(q, val) == _fmt(q, self.raw[q.addr]):
            self.edits.pop(q.addr, None)
        else:
            self.edits[q.addr] = val
        self._fill()

    def backup(self):
        if not self.raw:
            return
        fn, _ = QFileDialog.getSaveFileName(self, tr("Zapisz kopię parametrów"),
                                            f"parametry-{'grbl' if self.grbl else 'ruida'}.json",
                                            tr("Kopia parametrów (*.json)"))
        if fn:
            with open(fn, "w", encoding="utf-8") as f:
                json.dump({f"${q.addr}" if self.grbl else f"0x{q.addr:04X}":
                           {"nazwa": f"{q.group}: {q.name}", "surowa": self.raw[q.addr]}
                           for q in self.params if self.raw.get(q.addr) is not None}, f,
                          ensure_ascii=False, indent=1)

    def restore(self):
        fn, _ = QFileDialog.getOpenFileName(self, tr("Wczytaj kopię parametrów"), "",
                                            tr("Kopia parametrów (*.json)") if self.grbl else
                                            tr("Kopia parametrów (*.json *.lbset)"))
        if not fn:
            return
        if not self.raw:
            warn(self, tr("Najpierw odczytaj parametry ze sterownika, żeby było z czym porównać."))
            return
        if fn.lower().endswith(".lbset") and not self.grbl:
            self._lbset(fn)
            return
        try:
            with open(fn, encoding="utf-8") as f:
                # klucze "$30" (GRBL) i "0x0030" (Ruida) różnią się celowo: kopii nie da się pomylić
                d = {int(k.removeprefix("$"), 10) if self.grbl else int(k, 16): int(v["surowa"])
                     for k, v in json.load(f).items()}
        except (OSError, ValueError, KeyError, TypeError) as e:
            warn(self, tr("To nie jest prawidłowa kopia parametrów: {e}", e=e))
            return
        ok = {q.addr for q in self.params}
        self.edits = {a: v for a, v in d.items() if a in ok and self.raw.get(a) not in (None, v)}
        self._fill()
        self.win.say(tr("Różnic względem sterownika: {a}. Nic jeszcze nie zapisano.", a=len(self.edits)))

    def _lbset(self, fn):
        """Kopia parametrów z LightBurna. Zaznacza różnice, niczego nie zapisuje do sterownika."""
        from ..formats import lightburn as lb
        try:
            it = next((i for i in lb.read(fn) if i.kind == "params"), None)
        except (OSError, ValueError) as e:
            it = None
            warn(self, tr("To nie jest prawidłowa kopia parametrów: {e}", e=e))
        if it is None:
            return
        self.edits = {}
        for q in PARAMS:
            v, have = it.data["values"].get(q.addr), self.raw.get(q.addr)
            # LightBurn zaokrągla procenty do całych, więc mniejsza różnica niczego nie znaczy
            if v is not None and have is not None and abs(q.to_ui(have) - v) > (0.51 if q.unit == "%" else 0.0006):
                self.edits[q.addr] = q.to_raw(v)
        self._fill()
        t = tr("Różnic względem sterownika: {a}. Nic jeszcze nie zapisano.", a=len(self.edits))
        self.win.say(t)
        if it.data["other"]:
            warn(self, t + "\n\n" + tr("Pozycji z pliku, których program nie porównuje: {a}. Nie ma pewności, jak "
                                       "LightBurn je zapisuje, więc sprawdź je sam. Lista jest w szczegółach.",
                                       a=len(it.data["other"])),
                 "LaserPilot", "\n".join(f"{n}: {v}" for n, v in it.data["other"]))

    def write(self):
        if not self.edits:
            warn(self, tr("Nie zmieniono żadnego parametru."))
            return
        name = {q.addr: q for q in self.all}
        lines = [f"• {name[a].group}: {name[a].name}: {_fmt(name[a], self.raw[a])} → "
                 f"{_fmt(name[a], v)}" for a, v in self.edits.items()]
        more = tr("\n... i {a} więcej", a=len(lines) - 25) if len(lines) > 25 else ""
        if ask(self, tr("Zapis parametrów"), tr("Zapisać do sterownika te zmiany?\n\n") + "\n".join(lines[:25])
               + more, tr("Zapisz"), danger=True):
            self.win.machine.write_params(dict(self.edits))
            QTimer.singleShot(300, self.read)
