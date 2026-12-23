"""Okno „Znaczniki druku”: kamera na głowicy, odczyt znaczników, offset plamki, skan stołu."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import cv2
import numpy as np
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFileDialog, QFormLayout, QHeaderView,
                               QLabel, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from ..core import geometry as g
from ..core import raster
from ..core import vision as v
from ..core.model import TOOL_BASE, Cut, Document, Layer, Shape
from ..core.planner import build_plan
from ..core.simcam import SimCamera
from ..formats.printsheet import PAGES, export_print_pdf
from ..i18n import tr
from ..core.job import Aborted, LinkError
from ..core.job import JobError, JobOptions
from ..drivers import build_job
from .cam import SIM, Camera, CameraView, to_image
from .widgets import Combo, Form, Int, Num, ask, button, on_change, row, warn

MAX_ERROR = 0.5                          # [mm] większy rozrzut znaczników wymaga potwierdzenia


@dataclass
class MarkJob:
    """Stan dopasowania projektu do wydruku; żyje w oknie głównym, także po zamknięciu tego okna."""
    design: list = field(default_factory=list)       # znaczniki w projekcie
    found: list = field(default_factory=list)        # te same znaczniki na stole (None = nieodczytany)
    auto: bool = True                                # znalezione w projekcie (można sprawdzić ponownie)
    fit: v.Fit | None = None
    on: bool = False
    used: bool = False                               # odczyt posłużył już do jednego zadania

    def pairs(self):
        return [(d, f) for d, f in zip(self.design, self.found) if f is not None]


def head_cam(dev) -> v.HeadCam:
    return v.HeadCam(tuple(dev.head_cam), tuple(dev.head_cam_size) or (0, 0), dev.cam_dx, dev.cam_dy)


class HeadRig:
    """Łączy ruch głowicy z kamerą dla vision.Seeker (współrzędne dokumentu)."""

    def __init__(self, moves, camera: Camera, dev, note):
        self.mv, self.cam, self.dev, self.note = moves, camera, dev, note

    def goto(self, x, y):
        self.mv.goto(*self.dev.to_machine(x, y), self.dev.cam_speed)

    def pos(self):
        return self.dev.from_machine(*self.mv.pos())

    def grab(self, quick=False):
        self.mv.check()
        t = time.monotonic()
        if not quick:
            self.mv.sleep(self.dev.cam_delay / 1000)
            t = time.monotonic()
        f = self.cam.wait(t, self.mv.abort)
        self.mv.check()
        return f


class VisionDialog(QDialog):
    note = Signal(str)
    ended = Signal(object, object, str)              # (co dalej, wynik, błąd)
    marked = Signal(int, tuple)

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(tr("Znaczniki druku i kamera na głowicy"))
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(1040, 680)
        self.camera = Camera(self._sim_frame)
        self.camera.frame.connect(self._frame)
        self.camera.failed.connect(self._cam_failed)
        self.simcam = SimCamera()
        self._burn = np.zeros((0, 4))
        self._abort = None
        self._mode = None                            # „mark” / „offset”: co znaczy kliknięcie w obraz
        self._last_det = 0.0
        self._size = None
        self.live = []
        self.beam = None                             # miejsce wypalonego znaku próbnego
        self.scan = None
        d = self.dev
        h = QVBoxLayout(self)
        items = {i: tr("Kamera {n}", n=i) for i in range(6)}
        if d.link == "sim":
            items[SIM] = tr("Kamera symulowana")
        self.idx = Combo(items, SIM if d.link == "sim" else max(0, d.head_cam_index))
        self.power = button(tr("Włącz kamerę"), "camera", self.toggle)
        self.props = button(tr("Ostrość i ekspozycja..."), fn=self.camera.show_settings,
                            tip=tr("Otwiera okno sterownika kamery. Wyłącz autofokus i ustaw ostrość na materiał."))
        self.sheet = button(tr("Połóż wirtualny wydruk"), fn=self.lay_sheet,
                            tip=tr("Kładzie krzywo wydruk bieżącego projektu na stole symulatora."))
        self.sheet.setVisible(d.link == "sim")
        h.addWidget(row(self.idx, self.power, self.props, self.sheet, stretch=True))
        body = QWidget()
        b = row(body)
        h.addWidget(b, 1)
        left = QVBoxLayout(body)
        left.setContentsMargins(0, 0, 0, 0)
        self.view = CameraView()
        self.view.message = tr("Zamocuj kamerę na głowicy, obiektywem w dół, i ją włącz.")
        self.view.clicked.connect(self._click)
        self.view.double.connect(self.drive)
        left.addWidget(self.view, 1)
        left.addWidget(QLabel(tr("Dwuklik w obraz: najedź kamerą w to miejsce. Strzałki są w panelu Ruch.")))
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(430)
        b.layout().addWidget(self.tabs)
        b.layout().setStretch(0, 1)
        self._tab_marks()
        self._tab_camera()
        self._tab_scan()
        self.msg = QLabel("")
        self.msg.setWordWrap(True)
        self.msg.setMinimumHeight(34)
        self.abort_b = button(tr("Przerwij"), "stop", self.cancel)
        self.abort_b.hide()
        m = row(self.msg, self.abort_b)
        m.layout().setStretch(0, 1)
        h.addWidget(m)
        self.note.connect(self.msg.setText)
        self.ended.connect(self._ended)
        self.marked.connect(self._marked)
        win.machine.error.connect(self._machine_error)
        self.refresh()

    # ------------------------------------------------------------ budowa
    @property
    def dev(self):
        return self.win.settings.device

    @property
    def job(self) -> MarkJob:
        return self.win.vis

    def _tab_marks(self):
        d, w = self.dev, QWidget()
        q = QVBoxLayout(w)
        f = QFormLayout()
        q.addLayout(f)
        self.kind = Combo({"disc": tr("pełne koło"), "ring": tr("pierścień"), "cross": tr("krzyż"),
                           "square": tr("kwadrat")}, d.mark_kind)
        self.size = Num(d.mark_size, 1, 50, 2, 0.5, " mm")
        self.light = QCheckBox(tr("jasne na ciemnym"))
        self.light.setChecked(not d.mark_dark)
        f.addRow(tr("Znacznik"), row(self.kind, self.size, self.light, stretch=True))
        for x in (self.kind, self.size, self.light):
            on_change(x, self._store)
        q.addWidget(QLabel("<b>1. " + tr("Znaczniki w projekcie") + "</b>"))
        q.addWidget(row(button(tr("Znajdź"), fn=self.find_design,
                               tip=tr("Szuka w projekcie kształtów o podanym rodzaju i wielkości.")),
                        button(tr("Z zaznaczenia"), fn=self.from_selection,
                               tip=tr("Środki zaznaczonych kształtów staną się znacznikami.")),
                        button(tr("Wstaw nowe..."), fn=self.insert),
                        button(tr("PDF do druku..."), fn=self.pdf,
                               tip=tr("Zapisuje projekt razem ze znacznikami w skali 1:1.")), stretch=True))
        self.t = QTableWidget(0, 4)
        self.t.setHorizontalHeaderLabels([tr("Nr"), tr("W projekcie X / Y"), tr("Na stole X / Y"), tr("Błąd")])
        self.t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.t.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.t.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.t.verticalHeader().hide()
        self.t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        q.addWidget(self.t, 1)
        q.addWidget(QLabel("<b>2. " + tr("Odczyt z wydruku (laser wyłączony)") + "</b>"))
        self.start = Int(1, 1, 99)
        self.read_b = button(tr("Odczytaj znaczniki"), "camera", lambda: self.read(True),
                             tip=tr("Najpierw ustaw kamerę tak, aby widziała wybrany znacznik."))
        self.next_b = button(tr("Następny arkusz"), fn=lambda: self.read(False),
                             tip=tr("Zaczyna w miejscu, w którym znacznik leżał poprzednio."))
        q.addWidget(row(QLabel(tr("Kamera widzi znacznik nr")), self.start, self.read_b, self.next_b, stretch=True))
        self.click_b = button(tr("Wskaż zaznaczony ręcznie"), fn=lambda: self._arm("mark"), check=True,
                              tip=tr("Gdy znacznik jest uszkodzony: wybierz go w tabeli, ustaw nad nim kamerę i "
                                     "kliknij jego środek na obrazie."))
        self.then = QCheckBox(tr("po odczycie od razu uruchom cięcie"))
        q.addWidget(row(self.click_b, self.then, stretch=True))
        q.addWidget(QLabel("<b>3. " + tr("Dopasowanie") + "</b>"))
        self.fit = Combo({"auto": tr("automatyczne"), "shift": tr("tylko przesunięcie"),
                          "rigid": tr("obrót"), "similar": tr("obrót i skala"),
                          "affine": tr("obrót, skala X i Y, skos (od 3)"),
                          "persp": tr("z perspektywą (od 4)")}, d.mark_fit)
        on_change(self.fit, self._store)
        self.on = QCheckBox(tr("Dopasuj cięcie do wydruku"))
        self.on.toggled.connect(self._switch)
        q.addWidget(row(self.fit, self.on, stretch=True))
        self.res = QLabel("")
        self.res.setWordWrap(True)
        q.addWidget(self.res)
        self.tabs.addTab(w, tr("Znaczniki"))

    def _tab_camera(self):
        d, w = self.dev, QWidget()
        q = QVBoxLayout(w)

        def text(t):
            la = QLabel(t)
            la.setWordWrap(True)
            q.addWidget(la)
            return la
        text("<b>1. " + tr("Skala kamery") + "</b>")
        text(tr("Połóż wydrukowany znacznik, ustaw nad nim kamerę na wysokości roboczej i uruchom kalibrację. "
                "Głowica przejedzie kilka małych odcinków z wyłączonym laserem."))
        self.cal_b = button(tr("Kalibruj kamerę"), "camera", self.calibrate)
        self.cal_l = QLabel("")
        self.cal_l.setWordWrap(True)
        q.addWidget(row(self.cal_b, self.cal_l, stretch=True))
        text("<b>2. " + tr("Offset kamery względem plamki lasera") + "</b>")
        text(tr("Wpisz go, jeśli go znasz, albo zmierz: wypal kółko na skrawku papieru, najedź na nie kamerą i "
                "naciśnij „Zmierz offset”."))
        self.dx = Num(d.cam_dx, -500, 500, 3, 0.1, " mm", tr("dodatni: kamera jest na prawo od plamki"))
        self.dy = Num(d.cam_dy, -500, 500, 3, 0.1, " mm", tr("dodatni: kamera jest bliżej operatora niż plamka"))
        q.addWidget(row(QLabel(tr("X (w prawo +)")), self.dx, QLabel(tr("  Y (do siebie +)")), self.dy, stretch=True))
        self.bp, self.bs = Num(15, 1, 100, 0, 1, " %"), Num(20, 1, 500, 0, 5, " mm/s")
        self.burn_b = button(tr("Wypal kółko..."), fn=self.burn)
        q.addWidget(row(QLabel(tr("Moc")), self.bp, QLabel(tr("Prędkość")), self.bs, self.burn_b, stretch=True))
        self.off_b = button(tr("Zmierz offset"), "camera", self.measure_offset)
        self.offc_b = button(tr("Wskaż ręcznie"), fn=lambda: self._arm("offset"), check=True,
                             tip=tr("Kliknij środek wypalonego znaku na obrazie z kamery."))
        q.addWidget(row(self.off_b, self.offc_b,
                        button(tr("Plamka jest tutaj"), fn=self.beam_here,
                               tip=tr("Zapamiętuje pozycję głowicy, jeśli znak wypalono impulsem z panelu maszyny.")),
                        stretch=True))
        text("<b>3. " + tr("Korekta linii cięcia") + "</b>")
        text(tr("Jeśli po próbie linia cięcia omija druk, wpisz, o ile ją przesunąć."))
        self.cx = Num(d.cut_dx, -20, 20, 3, 0.05, " mm", tr("dodatni przesuwa cięcie w prawo"))
        self.cy = Num(d.cut_dy, -20, 20, 3, 0.05, " mm", tr("dodatni przesuwa cięcie w stronę operatora"))
        q.addWidget(row(QLabel(tr("X (w prawo +)")), self.cx, QLabel(tr("  Y (do siebie +)")), self.cy, stretch=True))
        text("<b>" + tr("Szukanie") + "</b>")
        self.delay = Int(d.cam_delay, 0, 5000, " ms", tr("Czekanie po ruchu, aż głowica i obraz się uspokoją."))
        self.speed = Num(d.cam_speed, 5, 1000, 0, 10, " mm/s")
        self.tol = Num(d.mark_tol, 5, 60, 0, 5, " %", tr("O ile znacznik może się różnić wielkością."))
        self.reach = Num(d.mark_reach, 0, 300, 0, 10, " mm", tr("Jak daleko od spodziewanego miejsca szukać."))
        q.addWidget(row(QLabel(tr("Uspokojenie")), self.delay, QLabel(tr("Prędkość")), self.speed, stretch=True))
        q.addWidget(row(QLabel(tr("Tolerancja")), self.tol, QLabel(tr("Zasięg")), self.reach, stretch=True))
        q.addStretch()
        for x in (self.cx, self.cy, self.delay, self.speed, self.tol, self.reach):
            on_change(x, self._store)
        for x in (self.dx, self.dy):
            on_change(x, self._offset_typed)
        self.tabs.addTab(w, tr("Kamera i offset"))

    def _tab_scan(self):
        w = QWidget()
        q = QVBoxLayout(w)
        la = QLabel(tr("Kamera objedzie obszar i złoży z ujęć jeden obraz w skali stołu. Pokaże się on pod "
                       "projektem, więc można układać kształty na resztkach materiału albo obrysować wydruk bez "
                       "znaczników."))
        la.setWordWrap(True)
        q.addWidget(la)
        self.margin = Num(5, 0, 200, 0, 5, " mm")
        self.scan_b = button(tr("Skanuj obszar projektu"), "camera", self.do_scan,
                             tip=tr("Prostokąt wokół zaznaczenia, a bez zaznaczenia wokół całego projektu."))
        q.addWidget(row(QLabel(tr("Margines")), self.margin, self.scan_b, stretch=True))
        self.ins_b = button(tr("Wstaw skan jako obraz"), fn=self.scan_image)
        self.con_b = button(tr("Obrysuj kontury..."), fn=self.contours)
        self.clr_b = button(tr("Usuń nakładkę"), fn=self.clear_scan)
        q.addWidget(row(self.ins_b, self.con_b, self.clr_b, stretch=True))
        q.addStretch()
        self.tabs.addTab(w, tr("Skan i kontury"))

    # ------------------------------------------------------------ ustawienia
    def _store(self):
        d = self.dev
        d.mark_kind, d.mark_size, d.mark_dark = self.kind.key(), self.size.value(), not self.light.isChecked()
        d.mark_fit = self.fit.key()
        d.cut_dx, d.cut_dy = self.cx.value(), self.cy.value()
        d.cam_delay, d.cam_speed = self.delay.value(), self.speed.value()
        d.mark_tol, d.mark_reach = self.tol.value(), self.reach.value()
        self.win.settings.save()
        self._refit()

    def _offset_typed(self):
        d = self.dev
        d.cam_dx, d.cam_dy, d.cam_offset_ok = self.dx.value(), self.dy.value(), True
        self.win.settings.save()
        self._drop_found(tr("Offset się zmienił. Odczytaj znaczniki ponownie."))

    def _drop_found(self, why):
        j = self.job
        if any(f is not None for f in j.found):
            j.found = [None] * len(j.design)
            self.note.emit(why)
        self._refit()

    # ------------------------------------------------------------ kamera
    def _sim_frame(self):
        d, s = self.dev, self.win.machine._sim
        x = y = 0
        if s:
            x, y = s.m.pos["x"], s.m.pos["y"]
            n = len(s.m.trace)
            if n < len(self._burn):
                self._burn = np.zeros((0, 4))
            if n > len(self._burn):
                a = np.array(s.m.trace[len(self._burn):n], float) / 1000
                a = np.hstack([np.stack(d.from_machine(a[:, i], a[:, i + 1]), 1) for i in (0, 2)])
                self._burn = np.vstack([self._burn, a])
            self.simcam.burn = lambda: self._burn
        return self.simcam.grab(d.from_machine(x / 1000, y / 1000))

    def toggle(self):
        if self.camera.on:
            self.camera.close()
            self.view.im = None
            self.view.update()
        else:
            self.dev.head_cam_index = self.idx.key()
            self.win.settings.save()
            self.camera.open(self.idx.key())
        self.power.setText(tr("Wyłącz kamerę") if self.camera.on else tr("Włącz kamerę"))
        self.idx.setEnabled(not self.camera.on)

    def _cam_failed(self, t):
        self.camera.close()
        self.power.setText(tr("Włącz kamerę"))
        self.idx.setEnabled(True)
        self.view.im = None
        self.view.message = t
        self.view.update()

    def _frame(self, f):
        self.camera.seen()
        if not self.camera.on:
            return
        self._size = f.shape[1], f.shape[0]
        t = time.monotonic()
        if t - self._last_det > (0.35 if self._abort is None else 1.0):
            self._last_det = t
            cam, d = head_cam(self.dev), self.dev
            w, h = self._size
            px = d.mark_size / cam.scale(w) if cam.ready else None
            ms = v.detect(f, d.mark_kind, px, d.mark_tol / 100, d.mark_dark)
            best = v.nearest(ms, (w - 1) / 2, (h - 1) / 2)
            self.live = [(m.x, m.y, m.size, m is best) for m in ms if m.score > 0.3 * ms[0].score][:8]
            if best and cam.ready:
                r = cam.rel(best.x, best.y, w, h)
                self.view.text = tr("znacznik: {d:.2f} mm, od środka X {x:.2f}  Y {y:.2f} mm",
                                    d=best.size * cam.scale(w), x=r[0], y=r[1])
            else:
                self.view.text = tr("widzę znacznik") if best else tr("brak znacznika w kadrze")
        self.view.marks = self.live
        self.view.set_frame(f)

    def _head(self):
        last = self.win.machine.last
        if not self.win.machine.is_connected or "x" not in last:
            return None
        return self.dev.from_machine(last["x"], last["y"])

    def _can_move(self, calibrated=True) -> bool:
        if self._abort is not None:
            return False
        if not self.camera.on or self._size is None:
            warn(self, tr("Najpierw włącz kamerę."))
            return False
        if calibrated and not head_cam(self.dev).ready:
            warn(self, tr("Najpierw skalibruj kamerę w zakładce „Kamera i offset”."))
            return False
        if self.dev.rotary:
            warn(self, tr("Wyłącz obrotnicę: odczyt znaczników działa na płaskim stole."))
            return False
        return self.win._ready()

    # ------------------------------------------------------------ praca w tle
    def _run(self, fn, then):
        """fn(rig) działa w wątku sterownika; then(wynik) w wątku okna."""
        dev, cam = self.dev, self.camera
        self.abort_b.show()
        for b in (self.read_b, self.next_b, self.cal_b, self.burn_b, self.off_b, self.scan_b):
            b.setEnabled(False)

        def run(mv):
            res, err = None, ""
            try:
                res = fn(HeadRig(mv, cam, dev, self.note.emit))
            except (v.VisionError, LinkError) as e:
                err = str(e)
            except Aborted:
                err = tr("Przerwano.")
            except Exception as e:      # noqa: BLE001 - wątek sterownika musi przeżyć
                err = tr("Błąd wewnętrzny ({k}): {e}", k=type(e).__name__, e=e)
            self.ended.emit(then, res, err)
        self._abort = self.win.machine.script(run)

    def _ended(self, then, res, err):
        self._idle()
        if err:
            self.msg.setText(err)
            self.win.console.add(err)
        else:
            then(res)

    def _idle(self):
        self._abort = None
        self.abort_b.hide()
        for b in (self.read_b, self.next_b, self.cal_b, self.burn_b, self.off_b, self.scan_b):
            b.setEnabled(True)
        self.refresh()

    def _machine_error(self, t):
        if self._abort is not None:
            self._idle()
            self.msg.setText(t)

    def cancel(self):
        if self._abort is not None:
            self.win.stop_job()

    def drive(self, x, y):
        """Najazd środkiem kamery na wskazane miejsce obrazu."""
        self._mode = None
        cam = head_cam(self.dev)
        if self._abort is not None or not cam.ready or not self._can_move():
            return
        r, p = cam.rel(x, y, *self._size), self._head()
        X, Y = self.dev.to_machine(p[0] + r[0], p[1] + r[1])
        if 0 <= X <= self.dev.width and 0 <= Y <= self.dev.height:
            self.win.machine.goto(X, Y, self.dev.cam_speed)

    # ------------------------------------------------------------ znaczniki w projekcie
    def _set_design(self, pts, auto):
        j = self.job
        j.design, j.found, j.auto = pts, [None] * len(pts), auto
        j.fit, j.on, j.used = None, False, False
        self.start.setRange(1, max(1, len(pts)))
        self.refresh()

    def find_design(self, quiet=False):
        d = self.win.canvas.doc
        ms = v.design_marks(d.shapes, self.dev.mark_kind, self.dev.mark_size)
        if not ms:
            if not quiet:
                warn(self, tr("W projekcie nie ma takich znaczników. Sprawdź rodzaj i wielkość albo wstaw nowe."))
            return
        self._protect([s for _, _, s in ms])
        # numeracja od lewego przodu, przeciwnie do ruchu wskazówek zegara
        p = np.array([(x, y) for x, y, _ in ms])
        c = p.mean(0)
        a = np.arctan2(c[1] - p[:, 1], p[:, 0] - c[0])
        o = np.argsort((a + math.pi) % (2 * math.pi), kind="stable")
        self._set_design([tuple(map(float, p[i])) for i in o], True)
        self.msg.setText(tr("Znalezione znaczniki: {n}.", n=len(ms)))

    def from_selection(self):
        sel = self.win.canvas.sel
        if not sel:
            warn(self, tr("Zaznacz w projekcie kształty, które są znacznikami."))
            return
        self._protect([q for s in sel for q, _ in s.leaves()])
        self._set_design([((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in (s.bbox() for s in sel)], False)

    def _protect(self, shapes):
        """Znaczniki mają zostać na wydruku: przenieś je na warstwę pomocniczą, która nie jest cięta."""
        doc = self.win.canvas.doc
        cut = [s for s in shapes if s.layer < TOOL_BASE and doc.layer(s.layer).output]
        if cut:
            doc.checkpoint()
            doc.layer(TOOL_BASE)
            for s in cut:
                s.layer = TOOL_BASE
            self.win.canvas.doc_changed()
            self.win.say(tr("Znaczniki przeniesiono na warstwę pomocniczą T1, więc nie będą cięte."))

    def insert(self):
        c = self.win.canvas
        art = c.sel or [s for s in c.doc.shapes]
        b = c.fast_bbox(art)
        if not b:
            warn(self, tr("Najpierw narysuj lub wczytaj projekt."))
            return
        f = Form(self, tr("Wstaw znaczniki"), tr("Znaczniki staną wokół zaznaczenia albo całego projektu. Czwarty "
                                                 "jest lekko przesunięty, żeby wykryć arkusz położony odwrotnie."))
        f.add("n", tr("Liczba"), Combo({4: "4", 3: "3", 2: "2"}))
        f.add("m", tr("Odstęp od projektu"), Num(8, 0, 200, 1, 1, " mm"))
        if not f.ask():
            return
        c.doc.layer(TOOL_BASE)
        new = v.make_marks(b, self.dev.mark_kind, self.dev.mark_size, f.val("m"), f.val("n"), TOOL_BASE)
        self.win.add_shapes(new, False)
        self.find_design()

    def _mark_shapes(self):
        return [s for _, _, s in v.design_marks(self.win.canvas.doc.shapes, self.dev.mark_kind, self.dev.mark_size)]

    def pdf(self):
        doc = self.win.canvas.doc
        if not doc.shapes:
            warn(self, tr("Projekt jest pusty."))
            return
        f = Form(self, tr("PDF do druku"), tr("Drukuj w skali 100%, bez dopasowania do strony."))
        f.add("page", tr("Strona"), Combo({"": tr("według projektu"), **{k: k for k in PAGES}}))
        f.add("lines", tr("Linie cięcia"), QCheckBox(tr("narysuj cienką linią")))
        f.f["lines"].setChecked(True)
        if not f.ask():
            return
        fn, _ = QFileDialog.getSaveFileName(self, tr("Zapisz PDF"), self.win.settings.ui.get("dir", ""), "PDF (*.pdf)")
        if fn:
            try:
                export_print_pdf(doc, fn, self._mark_shapes(), f.val("page"), f.val("lines"),
                                 self.dev.mark_kind != "ring")
                self.msg.setText(tr("Zapisano {f}", f=fn))
            except (OSError, ValueError) as e:
                warn(self, str(e))

    def lay_sheet(self):
        """Tylko symulator: wydruk leży krzywo, żeby było co mierzyć."""
        ms = self._mark_shapes()
        b = self.win.canvas.fast_bbox(self.win.canvas.doc.shapes)
        if not ms or not b:
            warn(self, tr("Najpierw wstaw znaczniki do projektu."))
            return
        c = np.array([(b[0] + b[2]) / 2, (b[1] + b[3]) / 2])
        t = math.radians(1.6)
        A = 1.002 * np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
        self.sheet_tf = lambda q: (np.asarray(q, float) - c) @ A.T + c + [11.3, -6.4]
        self.simcam.lay_sheet(self.win.canvas.doc.shapes, ms, self.sheet_tf, ring=self.dev.mark_kind == "ring")
        if self.win.machine._sim:
            self.win.machine._sim.m.trace.clear()
        self.msg.setText(tr("Wydruk leży obrócony o 1,6° i przesunięty o 13 mm. Odczytaj jego znaczniki."))

    # ------------------------------------------------------------ odczyt
    def _seeker(self, rig, cam=None, kind=None, size=None):
        d = self.dev
        return v.Seeker(rig, cam or head_cam(d), kind or d.mark_kind, size or d.mark_size, d.mark_tol / 100,
                        True if kind else d.mark_dark, d.mark_reach, (d.width, d.height))

    def read(self, here: bool):
        j, d = self.job, self.dev
        if not j.design:
            self.find_design()
            if not j.design:
                return
        if not self._can_move():
            return
        if not d.cam_offset_ok:
            warn(self, tr("Najpierw zmierz albo wpisz offset kamery w zakładce „Kamera i offset”."))
            return
        i0 = min(self.start.value(), len(j.design)) - 1
        o = v.order_marks(j.design, i0)
        pts = [j.design[i] for i in o]
        prev = j.found[i0]
        j.found, j.fit, j.on, j.used = [None] * len(pts), None, False, False
        self.refresh()
        size = self._size

        def run(rig):
            s = self._seeker(rig)
            if here:
                f = rig.grab()
                m = s._find(f)
                if m is None:
                    raise v.VisionError(tr("Kamera nie widzi znacznika nr {n}. Najedź nad niego i spróbuj ponownie.",
                                           n=i0 + 1))
                first = s.cam.locate(rig.pos(), m.x, m.y, *size)
            else:
                first = prev or pts[0]
            s.run(pts, first, lambda k, q: self.marked.emit(o[k], q))
        self._run(run, lambda _: self._read_done())

    def _marked(self, i, q):
        self.job.found[i] = q
        self.refresh()

    def _read_done(self):
        self._refit(True)
        j = self.job
        if j.fit is None:
            return
        if j.fit.max_error > MAX_ERROR:
            warn(self, tr("Znaczniki nie pasują dokładnie do projektu: największy błąd to {e:.2f} mm. Sprawdź, "
                          "czy arkusz leży płasko i czy wydruk ma skalę 100%.", e=j.fit.max_error))
            return
        self.msg.setText(tr("Znaczniki odczytane. Cięcie dopasuje się do wydruku."))
        if self.then.isChecked():
            self.win.start_job()

    def _refit(self, enable=False):
        """Liczy dopasowanie z odczytanych znaczników."""
        j = self.job
        pr = j.pairs()
        j.fit, err = None, ""
        if pr:
            kind = self.dev.mark_fit
            if kind != "auto" and v.NEED[kind] > len(pr) and len(pr) < len(j.design):
                kind = "auto"                       # w trakcie ręcznego wskazywania
            try:
                j.fit = v.fit_marks([a for a, _ in pr], [b for _, b in pr], kind)
                j.fit.shift = self.dev.cut_dx, self.dev.cut_dy
            except v.VisionError as e:
                err = str(e)
        if j.fit is None or len(pr) < len(j.design):
            j.on = False
        elif enable:
            j.on = True
        self.err = err
        if j.on:
            self._absolute()
        self.refresh()

    def _absolute(self):
        doc = self.win.canvas.doc
        self.win.pnc["on"] = False                  # dwa dopasowania naraz by się złożyły
        if doc.start_from != "absolute":
            doc.start_from = "absolute"
            self.win.panel.load_doc(doc)
            self.win.canvas.update()

    def _switch(self, on):
        j = self.job
        if on and (j.fit is None or len(j.pairs()) < len(j.design)):
            self.msg.setText(tr("Najpierw odczytaj wszystkie znaczniki."))
            on = False
        j.on = on
        if on:
            self._absolute()
        self.refresh()

    err = ""

    def refresh(self):
        j, d = self.job, self.dev
        er = dict(zip([i for i, f in enumerate(j.found) if f is not None], j.fit.errors)) if j.fit else {}
        cur = self.t.currentRow()
        self.t.setRowCount(len(j.design))
        for i, p in enumerate(j.design):
            f = j.found[i]
            cells = [str(i + 1), "{:.2f} / {:.2f}".format(*d.to_machine(*p)),
                     "{:.2f} / {:.2f}".format(*d.to_machine(*f)) if f is not None else "—",
                     f"{er[i]:.2f}" if i in er else ""]
            for c, t in enumerate(cells):
                self.t.setItem(i, c, QTableWidgetItem(t))
        if 0 <= cur < len(j.design):
            self.t.selectRow(cur)
        self.on.blockSignals(True)
        self.on.setChecked(j.on)
        self.on.blockSignals(False)
        if j.fit:
            a, b = j.fit.scales
            self.res.setText(tr("Obrót {a:.2f}°, skala X {x:.4f}, Y {y:.4f}, największy błąd {e:.2f} mm",
                                a=j.fit.angle, x=a, y=b, e=j.fit.max_error))
        else:
            self.res.setText(self.err or tr("Brak odczytanych znaczników."))
        cam = head_cam(d)
        if cam.ready:
            w, h = cam.size
            vw, vh = cam.scale(w) * w, cam.scale(w) * h
            self.cal_l.setText(tr("skala {s:.4f} mm/piksel, pole widzenia {w:.0f} × {h:.0f} mm",
                                  s=cam.scale(w), w=vw, h=vh))
        else:
            self.cal_l.setText(tr("nieskalibrowana"))
        for x, val in ((self.dx, d.cam_dx), (self.dy, d.cam_dy)):
            x.set(val)
        for b in (self.ins_b, self.con_b, self.clr_b):
            b.setEnabled(self.scan is not None)
        self.win.canvas.marks = list(j.design)
        self.win.canvas.update()

    # ------------------------------------------------------------ kliknięcia w obraz
    def _arm(self, mode):
        self._mode = None if self._mode == mode else mode
        self.click_b.setChecked(self._mode == "mark")
        self.offc_b.setChecked(self._mode == "offset")
        if self._mode:
            self.msg.setText(tr("Kliknij środek znaku na obrazie z kamery."))

    def _click(self, x, y):
        mode = self._mode
        if not mode:
            return
        self._arm(mode)
        cam, p = head_cam(self.dev), self._head()
        if not cam.ready or p is None or self._size is None:
            warn(self, tr("Potrzebne są połączenie ze sterownikiem i skalibrowana kamera."))
            return
        if mode == "mark":
            i = self.t.currentRow()
            if i < 0:
                warn(self, tr("Wybierz znacznik w tabeli."))
                return
            self.job.found[i] = cam.locate(p, x, y, *self._size)
            self.job.used = False
            self._refit(all(f is not None for f in self.job.found))
        elif self.beam is None:
            warn(self, tr("Najpierw wypal kółko albo naciśnij „Plamka jest tutaj”."))
        else:
            r = cam.rel(x, y, *self._size)
            self._set_offset(self.beam[0] - p[0] - r[0], self.beam[1] - p[1] - r[1])

    # ------------------------------------------------------------ kalibracja
    def calibrate(self):
        if self._can_move(False):
            self._run(lambda rig: self._seeker(rig).calibrate(), self._calibrated)

    def _calibrated(self, res):
        cam, rms = res
        d = self.dev
        d.head_cam, d.head_cam_size = list(cam.m), list(cam.size)
        self.win.settings.save()
        self._drop_found(tr("Kamera skalibrowana ponownie. Odczytaj znaczniki jeszcze raz."))
        self.msg.setText(tr("Kamera skalibrowana, błąd {e:.3f} mm.", e=rms))
        self.refresh()

    def beam_here(self):
        p = self._head()
        if p is None:
            warn(self, tr("Najpierw połącz się ze sterownikiem."))
            return
        self.beam = p
        self.msg.setText(tr("Zapamiętano miejsce plamki. Najedź kamerą na wypalony znak."))

    def burn(self):
        if self._abort is not None or not self.win._ready():
            return
        d, p, r = self.dev, self._head(), self.dev.mark_size / 2
        if p is None or not (r < p[0] < d.width - r and r < p[1] < d.height - r):
            warn(self, tr("Odsuń głowicę od krawędzi stołu."))
            return
        if not ask(self, tr("Wypalić kółko?"),
                   tr("Laser wypali kółko o średnicy {s:g} mm w miejscu głowicy, z mocą {m:g} % i prędkością "
                      "{v:g} mm/s. Połóż tam skrawek papieru lub sklejki, zamknij pokrywę i włącz wyciąg.",
                      s=2 * r, m=self.bp.value(), v=self.bs.value()), tr("Wypal"), danger=True):
            return
        doc = Document()
        doc.layers[0] = Layer(0, [Cut(mode="line", speed=self.bs.value(), max_power=self.bp.value(),
                                      min_power=self.bp.value())])
        doc.layer_order.append(0)
        doc.shapes.append(Shape.ellipse(p[0], p[1], r, r, 0))
        try:
            cmds = build_job(build_plan(doc, doc.shapes, p), d, JobOptions("absolute", None))
        except (JobError, ValueError) as e:
            warn(self, str(e))
            return
        self.beam = p
        self.win.machine.run_job(cmds)
        self.msg.setText(tr("Po wypaleniu najedź kamerą na kółko i naciśnij „Zmierz offset”."))

    def measure_offset(self):
        if self.beam is None:
            warn(self, tr("Najpierw wypal kółko albo naciśnij „Plamka jest tutaj”."))
            return
        if not self._can_move():
            return
        cam, d, beam = head_cam(self.dev), self.dev, self.beam
        rel = v.HeadCam(cam.m, cam.size, 0.0, 0.0)

        def run(rig):
            s = self._seeker(rig, rel, "ring", d.mark_size)
            if d.cam_offset_ok and s._find(rig.grab()) is None:
                q = beam[0] - d.cam_dx, beam[1] - d.cam_dy     # stary offset podpowie, gdzie jechać
                if s.inside(*q):
                    rig.goto(*q)
            return s.measure(*rig.pos())
        self._run(run, lambda q: self._set_offset(beam[0] - q[0], beam[1] - q[1]))

    def _set_offset(self, dx, dy):
        d = self.dev
        d.cam_dx, d.cam_dy, d.cam_offset_ok = round(dx, 3), round(dy, 3), True
        self.win.settings.save()
        self._drop_found("")
        self.msg.setText(tr("Offset zmierzony: X {x:.2f}, Y {y:.2f} mm.", x=dx, y=dy))
        self.refresh()

    # ------------------------------------------------------------ skan
    def do_scan(self):
        c, d = self.win.canvas, self.dev
        b = c.fast_bbox(c.sel or c.doc.shapes)
        if not b:
            warn(self, tr("Narysuj lub zaznacz prostokąt, który ma być zeskanowany."))
            return
        if not self._can_move():
            return
        k = self.margin.value()
        area = max(0.0, b[0] - k), max(0.0, b[1] - k), min(d.width, b[2] + k), min(d.height, b[3] + k)
        if area[2] - area[0] < 1 or area[3] - area[1] < 1:
            warn(self, tr("Obszar jest za mały albo leży poza stołem."))
            return
        cam = head_cam(d)
        pts = v.scan_grid(area, cam, (d.width, d.height))
        if len(pts) > 60 and not ask(self, tr("Skan"), tr("Skan wymaga {n} ujęć. Kontynuować?", n=len(pts))):
            return

        def run(rig):
            mo = v.Mosaic(area, cam)
            for i, p in enumerate(pts):
                rig.note(tr("Skanuję: ujęcie {i} z {n}", i=i + 1, n=len(pts)))
                rig.goto(*p)
                mo.add(rig.grab(), rig.pos())
            return mo.image(), area
        self._run(run, self._scanned)

    def _scanned(self, res):
        self.scan = res
        a, r = res
        c = self.win.canvas
        c.camera, c.camera_rect = QPixmap.fromImage(to_image(a)), QRectF(r[0], r[1], r[2] - r[0], r[3] - r[1])
        self.msg.setText(tr("Skan gotowy. Widać go pod projektem."))
        self.refresh()

    def _scan_shape(self, gray) -> Shape:
        from PIL import Image
        a, r = self.scan
        im = Image.fromarray(a.min(2) if gray else cv2.cvtColor(a, cv2.COLOR_BGR2RGB))
        return Shape.image(raster.to_png(im), r[2] - r[0], r[3] - r[1], (r[0] + r[2]) / 2, (r[1] + r[3]) / 2,
                           self.win.canvas.cur_layer)

    def _unfit(self):
        """Skan jest już we współrzędnych stołu, więc nie wolno go drugi raz dopasowywać."""
        if self.job.on:
            self.job.on = False
            self.win.say(tr("Wyłączono dopasowanie do znaczników: kontury ze skanu leżą już na właściwym miejscu."))
        self.refresh()

    def scan_image(self):
        if self.scan:
            s = self._scan_shape(False)
            self.win.add_shapes([s])
            self.win._images_layer([s])
            self._unfit()

    def contours(self):
        if not self.scan:
            return
        a = self.scan[0].min(2)
        f = Form(self, tr("Obrysuj kontury"))
        f.add("t", tr("Próg jasności"), Int(int(cv2.threshold(a, 0, 255, cv2.THRESH_OTSU)[0]), 1, 254))
        f.add("off", tr("Odsunięcie na zewnątrz"), Num(0, -20, 50, 2, 0.5, " mm"))
        f.add("min", tr("Pomijaj mniejsze niż"), Num(9, 0, 10000, 1, 1, " mm²"))
        f.add("holes", tr("Otwory"), QCheckBox(tr("obrysuj też wewnętrzne")))
        if not f.ask():
            return
        s = self._scan_shape(True)
        k = a.shape[1] / s.p["w"]
        rings = raster.trace(s.p, f.val("t"), 0, 1.0, max(4.0, f.val("min") * k * k), 0.8)
        cx, cy = s.m[4], s.m[5]
        rings = [q + [cx, cy] for q in rings]
        try:
            if not f.val("holes"):
                top = g.nesting(rings)[0]
                rings = [q for q, dep in zip(rings, top) if dep == 0]
            if f.val("off"):
                rings = g.offset_rings(rings, f.val("off"))
        except (ValueError, IndexError) as e:
            warn(self, str(e))
            return
        if not rings:
            warn(self, tr("Nie znaleziono konturów. Zmień próg jasności."))
            return
        self.win.add_shapes([Shape.from_rings([q], self.win.canvas.cur_layer) for q in rings])
        self.msg.setText(tr("Dodano kontury: {n}.", n=len(rings)))
        self._unfit()

    def clear_scan(self):
        self.scan = None
        self.win.canvas.camera = self.win.canvas.camera_rect = None
        self.refresh()

    # ------------------------------------------------------------ zamykanie
    _closed = False

    def _finish(self):
        if self._closed:
            return
        self._closed = True
        if self._abort is not None:
            self._abort.set()                       # głowica kończy bieżący ruch i staje
        self.win.machine.error.disconnect(self._machine_error)
        self.camera.close()
        if not self.job.on:
            self.win.canvas.marks = []
            self.win.canvas.update()

    def done(self, r):
        self._finish()
        super().done(r)

    def closeEvent(self, e):
        self._finish()
        super().closeEvent(e)
