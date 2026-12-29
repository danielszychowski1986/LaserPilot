"""Okna dialogowe: urządzenia, szyki, trasowanie, testy, zmienne, print & cut, kamera."""
from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PySide6.QtCore import QMarginsF, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QMenu,
                               QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from ..i18n import tr
from ..core import geometry as g
from ..core import lens as lens_
from ..core import raster
from ..core.devices import KINDS, new_device
from ..gcc.port import list_printers
from ..lihuiyu.codes import BOARDS
from ..ruida import protocol as p
from ..ruida.transport import list_serial_ports
from .drivers import DriversTab
from .widgets import (Combo, Form, Int, Num, SpeedNum, ask, button, on_change, row, set_value,
                      value_of, warn)


class DeviceDialog(QDialog):
    LINKS = {"ruida": {"usb": tr("USB (port COM)"), "udp": tr("Sieć Ethernet (UDP)"),
                       "tcp": tr("Sieć TCP (RDC8445S, moduły Wi-Fi)"), "sim": tr("Symulator")},
             "grbl": {"usb": tr("USB (port COM)"), "tcp": tr("Sieć Wi-Fi lub Ethernet (TCP)"),
                      "sim": tr("Symulator")},
             "m2": {"usb": "USB", "sim": tr("Symulator")},
             "gcc": {"printer": tr("Drukarka Windows (USB, LPT lub sieć)"), "lpt": tr("Bezpośrednio port LPT"),
                     "sim": tr("Symulator")}}
    # pola widoczne tylko dla niektórych rodzajów sterownika
    ONLY = {**dict.fromkeys(("model", "magic", "lasers"), ("ruida",)),
            **dict.fromkeys(("port", "host", "has_z", "z_table", "z_invert", "z_speed", "z_range"), ("ruida", "grbl")),
            **dict.fromkeys(("origin", "head_dx", "head_dy"), ("ruida", "grbl", "m2")),
            "frame_speed": ("ruida", "grbl", "gcc"),
            **dict.fromkeys(("m2_help", "board", "m2_power", "m2_jump", "m2_scale_x", "m2_scale_y"), ("m2",)),
            **dict.fromkeys(("baud", "tcp_port", "grbl_smax", "grbl_air", "grbl_home", "grbl_x0", "grbl_y0"), ("grbl",)),
            **dict.fromkeys(("printer", "lpt", "gcc_help", "max_speed", "gcc_x0", "gcc_raster"), ("gcc",))}

    def __init__(self, win, driver=False):
        """driver: otwórz od razu zakładkę ze sterownikiem."""
        super().__init__(win)
        self.setWindowTitle(tr("Urządzenia"))
        self.win = win
        self.devs = [copy.deepcopy(d) for d in win.settings.devices]
        self.cur = win.settings.current
        self.resize(700, 560)
        v = QVBoxLayout(self)
        h = QHBoxLayout()
        v.addLayout(h, 1)
        left = QVBoxLayout()
        h.addLayout(left)
        self.l = QListWidget()
        self.l.setMaximumWidth(210)
        left.addWidget(self.l)
        self.add_b = button(tr("Dodaj"))
        m = QMenu(self)
        for k, t in KINDS.items():
            m.addAction(t, lambda k=k: self.add(k))
        self.add_b.setMenu(m)
        left.addWidget(row(self.add_b, button(tr("Usuń"), fn=self.remove)))
        self.tabs = QTabWidget()
        h.addWidget(self.tabs, 1)
        self.f, self.form = {}, {}
        self._tab(tr("Połączenie"), [
            ("name", tr("Nazwa"), QLineEdit()), ("link", tr("Połączenie"), Combo(self.LINKS["ruida"])),
            ("printer", tr("Drukarka lasera"), Combo([("", tr("wybierz..."))] + [
                (n, f"{n}  ({dr}, {po})") for n, dr, po in list_printers()])),
            ("lpt", tr("Port LPT"), Combo([(f"LPT{i}", f"LPT{i}") for i in (1, 2, 3)])),
            ("gcc_help", "", self._note(tr(
                "Laser GCC jest dla Windows drukarką. Jeśli nie ma go na liście, dodaj go w zakładce Sterownik Windows."))),
            ("board", tr("Płytka"), Combo([(k, t) for k, t in BOARDS.items()])),
            ("m2_help", "", self._note(tr(
                "Nazwa jest nadrukowana na płytce, np. „6C6879-LASER-M2”. Sterownik USB zainstalujesz w zakładce "
                "Sterownik Windows. Klucz USB dołączony do lasera nie jest potrzebny."))),
            ("port", tr("Port COM"), Combo([("", tr("wykryj automatycznie"))] + [
                (d, f"{t}{tr('  (FTDI - możliwa Ruida)') if r else ''}") for d, t, r in list_serial_ports()])),
            ("baud", tr("Prędkość łącza"), Combo([(b, f"{b}") for b in (
                9600, 57600, 115200, 230400, 250000, 460800, 921600)])),
            ("host", tr("Adres IP"), QLineEdit()),
            ("tcp_port", tr("Port TCP"), Int(23, 1, 65535, tip=tr("Zwykle 23 (Telnet). Niektóre moduły używają 8080."))),
            ("model", tr("Model sterownika"), Combo([(k, k) for k in p.MODELS])),
            ("magic", tr("Wariant szyfrowania"), Combo([(-1, tr("automatycznie")), (0x88, "0x88 (644x, 844x, 6332)"),
                                                   (0x11, "0x11 (634XG)"), (0x38, "0x38")]))])
        self._tab(tr("Maszyna"), [
            ("width", tr("Szerokość pola X"), Num(0, 10, 10000, 1, 10, " mm")),
            ("height", tr("Głębokość pola Y"), Num(0, 10, 10000, 1, 10, " mm")),
            ("origin", tr("Zero maszyny"), Combo({"lt": tr("tył, lewa strona"), "rt": tr("tył, prawa strona"),
                                             "lb": tr("przód, lewa strona"), "rb": tr("przód, prawa strona")})),
            ("max_speed", tr("Prędkość przy 100 %"), Num(1524, 10, 5000, 0, 10, " mm/s", tr(
                "Spirit: 60 cali/s = 1524 mm/s. Służy do przeliczania prędkości i czasu pracy."))),
            ("gcc_x0", tr("Przesunięcie zera X"), Num(50, -200, 200, 1, 1, " mm", tr(
                "O tyle w prawo od zera maszyny zaczyna się stół. Oryginalny sterownik Spirita GX dodaje "
                "50 mm. Jeśli zadania z „Współrzędne bezwzględne” wychodzą przesunięte w bok, popraw tę "
                "wartość."))),
            ("gcc_raster", tr("Grawerowanie"), QCheckBox(tr("rastrem (szybsze, jeszcze niesprawdzone)"))),
            ("grbl_home", tr("Bazowanie"), QCheckBox(tr("maszyna ma krańcówki ($22)"))),
            ("grbl_smax", tr("Wartość S przy 100 %"), Num(1000, 1, 100000, 0, 100, "", tr(
                "Ustawienie $30. Program odczytuje je sam po połączeniu."))),
            ("grbl_air", tr("Nadmuch"), Combo({"M8": "M8", "M7": "M7", "": tr("brak sterowania")})),
            ("grbl_x0", tr("Zero stołu: X"), Num(0, -10000, 10000, 2, 1, " mm", tr(
                "Współrzędna maszyny w rogu stołu wybranym wyżej. Zwykle 0. Gdy po bazowaniu maszyna liczy "
                "ujemnie, program zaproponuje właściwą wartość."))),
            ("grbl_y0", tr("Zero stołu: Y"), Num(0, -10000, 10000, 2, 1, " mm")),
            ("m2_power", tr("Moc"), Combo({"knob": tr("ustawiana pokrętłem na maszynie"),
                                           "pulse": tr("z programu, impulsami lasera"),
                                           "pwm": tr("z programu, tylko M3 Nano")})),
            ("m2_jump", tr("Przejazdy"), QCheckBox(tr("szybkie, bez zatrzymywania programu"))),
            ("m2_scale_x", tr("Korekta wymiaru X"), Num(1, 0.5, 2, 5, 0.001, "", tr(
                "Wymiar z rysunku podziel przez zmierzony. Przykład: miało być 100 mm, wyszło 99,5 mm, wpisz 1,00503."))),
            ("m2_scale_y", tr("Korekta wymiaru Y"), Num(1, 0.5, 2, 5, 0.001)),
            ("max_power", tr("Ostrzegaj powyżej mocy"), Num(80, 1, 100, 0, 5, " %")),
            ("frame_speed", tr("Prędkość ramki"), Num(200, 1, 2000, 0, 10, " mm/s")),
            ("lasers", tr("Liczba laserów"), Combo({1: "1", 2: "2", 3: "3", 4: "4"})),
            ("has_z", tr("Oś Z"), QCheckBox(tr("maszyna ma silnik osi Z"))),
            ("z_table", tr("Oś Z porusza"), Combo({True: tr("stołem"), False: tr("głowicą")})),
            ("z_invert", "", QCheckBox(tr("odwróć kierunek Z"))),
            ("z_speed", tr("Prędkość osi Z"), Num(10, 0.1, 200, 1, 1, " mm/s")),
            ("z_range", tr("Limit ruchu Z w zadaniu"), Num(10, 0.1, 500, 1, 1, " mm", tr(
                "Zadanie, które chciałoby przesunąć oś Z dalej, nie zostanie uruchomione."))),
            ("head_dx", tr("Wskaźnik laserowy: X"), Num(0, -500, 500, 2, 1, " mm")),
            ("head_dy", tr("Wskaźnik laserowy: Y"), Num(0, -500, 500, 2, 1, " mm"))])
        self._tab(tr("Czas pracy"), [
            ("rapid_speed", tr("Prędkość przejazdów"), Num(500, 1, 5000, 0, 10, " mm/s")),
            ("acc_rapid", tr("Przyspieszenie przejazdów"), Num(3000, 10, 1e5, 0, 100, " mm/s²")),
            ("acc_cut", tr("Przyspieszenie cięcia"), Num(1000, 10, 1e5, 0, 100, " mm/s²")),
            ("acc_scan", tr("Przyspieszenie grawerowania"), Num(10000, 10, 1e6, 0, 500, " mm/s²")),
            ("corner_speed", tr("Prędkość na zakręcie"), Num(20, 1, 1000, 0, 5, " mm/s"))],
            tr("Te wartości służą tylko do szacowania czasu. Odczytaj je z parametrów sterownika."))
        self._tab(tr("Obrotnica"), [
            ("rotary", tr("Obrotnica"), QCheckBox(tr("włączona"))),
            ("rotary_axis", tr("Podłączona zamiast osi"), Combo({"x": "X", "y": "Y"})),
            ("rotary_kind", tr("Rodzaj"), Combo({"chuck": tr("uchwyt (chuck)"), "roller": tr("rolki")})),
            ("rotary_mm_per_rev", tr("Milimetrów na obrót"), Num(100, 0.1, 10000, 3, 1, " mm")),
            ("rotary_diameter", tr("Średnica przedmiotu"), Num(50, 0.1, 2000, 2, 1, " mm")),
            ("rotary_roller", tr("Średnica rolki"), Num(50, 0.1, 500, 2, 1, " mm"))],
            tr("Milimetry na obrót: o ile sterownik „myśli”, że przesunął oś, gdy obrotnica zrobi "
            "pełny obrót. Po pracy z obrotnicą pamiętaj ją wyłączyć."))
        self.scan = QTableWidget(12, 2)
        self.scan.setHorizontalHeaderLabels([tr("Prędkość [mm/s]"), tr("Przesunięcie [mm]")])
        self.scan.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        w = QWidget()
        q = QVBoxLayout(w)
        t = QLabel(tr("Korekta skanowania dwukierunkowego. Gdy krawędzie wypełnienia są postrzępione, "
                   "wpisz zmierzone przesunięcie dla kilku prędkości."))
        t.setWordWrap(True)
        q.addWidget(t)
        q.addWidget(self.scan)
        self.tabs.addTab(w, tr("Korekta skanu"))
        self.drv = DriversTab(self)
        self.drv.printer_added.connect(self._printer_added)
        self.tabs.addTab(self.drv, tr("Sterownik Windows"))
        v.addWidget(row(button(tr("Zapisz"), fn=self.accept), button(tr("Anuluj"), fn=self.reject)))
        self._list()
        self.l.setCurrentRow(self.cur)
        self._load()
        self.l.currentRowChanged.connect(self._switch)
        self.f["link"].currentIndexChanged.connect(lambda *_: self._link_rows())
        self.f["m2_power"].setToolTip(tr(
            "Impulsy: laser włącza się i gasi wiele razy na milimetr, więc mniejsza moc to krótsze błyski. Moc na maszynie "
            "ustaw wtedy na największą, jakiej używasz. Trzecia możliwość działa tylko na M3 Nano."))
        self.f["m2_jump"].setToolTip(tr("Wyłącz, jeśli po dłuższych przejazdach kontury są przesunięte. Praca będzie "
                                        "trwała dłużej."))
        self.f["z_invert"].setToolTip(tr("Naciśnij Z+ w panelu Ruch. Jeśli stół lub głowica rusza w dół zamiast w górę, "
                                         "zaznacz to pole."))
        self.f["has_z"].toggled.connect(lambda *_: self._z_rows())
        if driver:
            self.tabs.setCurrentWidget(self.drv)

    @staticmethod
    def _note(text):
        la = QLabel(text)
        la.setWordWrap(True)
        return la

    def _link_rows(self):
        """Tylko pola wybranego sposobu połączenia."""
        link, kind = self.f["link"].key(), self.devs[self.cur].kind
        if kind == "grbl":
            for k, on in (("port", "usb"), ("baud", "usb"), ("host", "tcp"), ("tcp_port", "tcp")):
                self.form[k].setRowVisible(self.f[k], link == on)
        if kind == "gcc":
            for k, on in (("printer", link == "printer"), ("lpt", link == "lpt"),
                          ("gcc_help", link == "printer")):
                self.form[k].setRowVisible(self.f[k], on)

    def _z_rows(self):
        on = self.devs[self.cur].kind in self.ONLY["has_z"] and self.f["has_z"].isChecked()
        for k in ("z_table", "z_invert", "z_speed", "z_range"):
            self.form[k].setRowVisible(self.f[k], on)

    def _tab(self, title, fields, note=""):
        w = QWidget()
        f = QFormLayout(w)
        if note:
            la = QLabel(note)
            la.setWordWrap(True)
            f.addRow(la)
        for k, t, x in fields:
            self.f[k], self.form[k] = x, f
            f.addRow(t, x)
        self.tabs.addTab(w, title)

    def _list(self):
        self.l.blockSignals(True)
        self.l.clear()
        self.l.addItems([d.name for d in self.devs])
        self.l.setCurrentRow(self.cur)
        self.l.blockSignals(False)

    def _load(self):
        d = self.devs[self.cur]
        self.f["link"].clear()
        for k, t in self.LINKS[d.kind].items():
            self.f["link"].addItem(t, k)
        for k, kinds in self.ONLY.items():
            self.form[k].setRowVisible(self.f[k], d.kind in kinds)
        for i in (3, 4):                                 # obrotnica i korekta skanu
            self.tabs.setTabVisible(i, d.kind != "gcc")
        for k, w in self.f.items():
            if k in ("gcc_help", "m2_help"):
                continue
            if k == "lpt":
                w.set(d.port if d.port.startswith("LPT") else "LPT1")
            elif k == "printer" and d.printer and w.findData(d.printer) < 0:
                w.addItem(tr("{a} (niezainstalowana)", a=d.printer), d.printer)
                w.set(d.printer)
            elif k == "origin":
                w.set(("r" if d.origin_right else "l") + ("b" if d.origin_front else "t"))
            elif k == "port" and d.port and w.findData(d.port) < 0:
                w.addItem(tr("{a} (niepodłączony)", a=d.port), d.port)
                w.set(d.port)
            else:
                set_value(w, getattr(d, k))
        self.drv.load(d.kind)
        self._link_rows()
        self._z_rows()
        self.scan.clearContents()
        self.scan.setRowCount(max(12, len(d.scan_offsets) + 2))
        for r, (a, b) in enumerate(d.scan_offsets):
            self.scan.setItem(r, 0, QTableWidgetItem(f"{a:g}"))
            self.scan.setItem(r, 1, QTableWidgetItem(f"{b:g}"))

    def _store(self):
        d = self.devs[self.cur]
        for k, w in self.f.items():
            if d.kind not in self.ONLY.get(k, (d.kind,)):
                continue                                 # pole innego rodzaju maszyny
            if k in ("gcc_help", "m2_help"):
                continue
            if k == "lpt":
                d.port = w.key()
            elif k == "origin":
                d.origin_right, d.origin_front = w.key()[0] == "r", w.key()[1] == "b"
            else:
                setattr(d, k, value_of(w))
        d.scan_offsets = []
        for r in range(self.scan.rowCount()):
            try:
                a, b = (float(self.scan.item(r, c).text().replace(",", ".")) for c in (0, 1))
                d.scan_offsets.append([a, b])
            except (AttributeError, ValueError):
                continue

    def _switch(self, i):
        if i < 0:
            return
        self._store()
        self.cur = i
        self._list()
        self._load()

    def add(self, kind="ruida"):
        self._store()
        self.devs.append(new_device(kind, len(self.devs) + 1))
        self.cur = len(self.devs) - 1
        self._list()
        self._load()

    def remove(self):
        if len(self.devs) > 1 and ask(self, tr("Urządzenia"), tr("Usunąć profil „{a}”?", a=self.devs[self.cur].name),
                                      tr("Usuń"), danger=True):
            del self.devs[self.cur]
            self.cur = max(0, self.cur - 1)
            self._list()
            self._load()

    def _printer_added(self, name):
        """Nowa drukarka od razu jest wybrana w profilu lasera."""
        w = self.f["printer"]
        if w.findData(name) < 0:
            w.addItem(name, name)
        if self.devs[self.cur].kind == "gcc":
            self.f["link"].set("printer")
            w.set(name)
            self._link_rows()

    def accept(self):
        if self.drv.busy:                                # wynik instalacji musi mieć dokąd wrócić
            return
        self._store()
        super().accept()

    def reject(self):
        if not self.drv.busy:
            super().reject()


# ------------------------------------------------------------ edycja
def grid_array(win):
    b = win.canvas.fast_bbox(win.canvas.sel)
    f = Form(win, tr("Szyk prostokątny"))
    f.add("nx", tr("Kolumny"), Int(3, 1, 500))
    f.add("ny", tr("Wiersze"), Int(3, 1, 500))
    f.add("gap", tr("Odległość liczona"), Combo({True: tr("między krawędziami"), False: tr("między środkami")}))
    f.add("dx", tr("Odstęp X"), Num(2, -5000, 5000, 3, 1, " mm"))
    f.add("dy", tr("Odstęp Y"), Num(2, -5000, 5000, 3, 1, " mm"))
    f.add("shift", tr("Przesunięcie co drugiego wiersza"), Num(0, -5000, 5000, 3, 1, " mm"))
    f.add("mirror", "", QCheckBox(tr("Odbij co drugą kolumnę")))
    f.add("group", "", QCheckBox(tr("Zgrupuj wynik")))
    info = QLabel()
    f.extra.addWidget(info)

    def upd():
        k = f.val("gap")
        w = f.val("nx") * (f.val("dx") + (b[2] - b[0] if k else 0)) - (f.val("dx") if k else 0)
        h = f.val("ny") * (f.val("dy") + (b[3] - b[1] if k else 0)) - (f.val("dy") if k else 0)
        info.setText(tr("Całość: ok. {w:.1f} × {h:.1f} mm", w=w, h=h))
    for w in f.f.values():
        on_change(w, upd)
    upd()
    if f.ask():
        return {k: f.val(k) for k in f.f}


def pack_dialog(win):
    """Ustawienia układania; ostatnio użyte wartości są zapamiętywane."""
    last = win.settings.ui.get("nest", {})
    f = Form(win, tr("Ułóż ciasno na stole"), tr(
        "Układa zaznaczone kształty, a bez zaznaczenia wszystkie. Otwory i napisy przesuwają się razem ze swoją "
        "częścią. Zablokowane kształty zostają na miejscu i są omijane."), tr("Ułóż"))
    f.add("how", tr("Sposób"), Combo({"outline": tr("według obrysu (ciaśniej)"), "rect": tr("prostokątami (szybciej)")},
                                     last.get("how", "outline")))
    f.add("gap", tr("Odstęp między częściami"), Num(last.get("gap", 2), 0, 500, 2, 0.5, " mm"))
    f.add("margin", tr("Odstęp od krawędzi"), Num(last.get("margin", 2), 0, 500, 2, 0.5, " mm"))
    f.add("rotate", tr("Obracanie"), Combo({"0": tr("bez obracania"), "180": tr("co 180° (zachowuje kierunek słojów)"),
                                             "90": tr("co 90°"), "45": tr("co 45°"), "15": tr("co 15° (wolno)")},
                                            last.get("rotate", "90")))
    f.add("where", tr("Miejsce"), Combo({"table": tr("cały stół"), "last": tr("wewnątrz ostatnio zaznaczonego kształtu")}))
    f.add("seconds", tr("Szukaj lepszego układu przez"), Int(last.get("seconds", 5), 0, 600, " s"))

    def rows():
        for k in ("margin", "rotate", "where", "seconds"):
            f.f[k].setEnabled(f.val("how") == "outline")
    on_change(f.f["how"], rows)
    rows()
    if f.ask():
        o = {k: f.val(k) for k in f.f}
        win.settings.ui["nest"] = {k: v for k, v in o.items() if k != "where"}
        return o


def circular_array(win):
    b = win.canvas.fast_bbox(win.canvas.sel)
    f = Form(win, tr("Szyk kołowy"))
    f.add("n", tr("Liczba elementów"), Int(6, 2, 1000))
    dv = win.settings.device
    x, y = dv.to_machine((b[0] + b[2]) / 2, b[3] + 30)
    f.add("cx", tr("Środek X"), Num(x, -5000, 5000, 3, 1, " mm"))
    f.add("cy", tr("Środek Y"), Num(y, -5000, 5000, 3, 1, " mm"))
    f.add("total", tr("Kąt całkowity"), Num(360, -360, 360, 2, 15, "°"))
    f.add("rotate", "", QCheckBox(tr("Obracaj kopie")))
    f.f["rotate"].setChecked(True)
    if f.ask():
        d = {k: f.val(k) for k in f.f}
        d["cx"], d["cy"] = dv.from_machine(d["cx"], d["cy"])
        return d


def offset_dialog(win):
    f = Form(win, tr("Offset"))
    f.add("dist", tr("Odległość"), Num(2, 0.001, 1000, 3, 0.5, " mm"))
    f.add("dir", tr("Kierunek"), Combo({"out": tr("na zewnątrz"), "in": tr("do wewnątrz"), "both": tr("w obie strony")}))
    f.add("corners", tr("Narożniki"), Combo({"round": tr("zaokrąglone"), "mitre": tr("ostre"), "bevel": tr("ścięte")}))
    f.add("together", "", QCheckBox(tr("Zaznaczenie jako jeden obrys")))
    f.f["together"].setChecked(True)
    f.add("delete", "", QCheckBox(tr("Usuń oryginał")))
    if f.ask():
        return {k: f.val(k) for k in f.f}


class ImageLabel(QWidget):
    """Obraz z konturami nałożonymi na wierzch (podgląd trasowania)."""

    def __init__(self, png_p):
        super().__init__()
        im = raster.adjust(raster.open_gray(png_p["png"]), png_p)
        im.thumbnail((1400, 1400))
        a = np.asarray(im).copy()
        self.pm = QPixmap.fromImage(QImage(a.data, a.shape[1], a.shape[0], a.shape[1],
                                           QImage.Format.Format_Grayscale8).copy())
        self.w, self.h = png_p["w"], png_p["h"]
        self.rings = []
        self.setMinimumSize(520, 400)

    def paintEvent(self, _):
        pt = QPainter(self)
        pt.setRenderHint(QPainter.RenderHint.Antialiasing)
        k = min(self.width() / self.w, self.height() / self.h)
        r = QRectF((self.width() - self.w * k) / 2, (self.height() - self.h * k) / 2, self.w * k, self.h * k)
        pt.setOpacity(0.55)
        pt.drawPixmap(r, self.pm, QRectF(self.pm.rect()))
        pt.setOpacity(1)
        pt.setPen(QPen(QColor("#d8003a"), 1.2))
        from .canvas import to_qpath
        pt.translate(r.center())
        pt.scale(k, k)
        pen = pt.pen()
        pen.setCosmetic(True)
        pt.setPen(pen)
        pt.drawPath(to_qpath(g.rings_to_path(self.rings)))
        pt.end()


class TraceDialog(Form):
    def __init__(self, win, shape):
        super().__init__(win, tr("Trasuj obraz"), ok=tr("Utwórz ścieżki"))
        self.shape = shape
        self.view = ImageLabel(shape.p)
        self.layout().insertWidget(0, self.view, 1)
        self.add("cutoff", tr("Od jasności"), Int(0, 0, 255))
        self.add("threshold", tr("Do jasności"), Int(128, 0, 255))
        self.add("smooth", tr("Wygładzanie"), Num(1, 0, 10, 1, 0.5))
        self.add("simplify", tr("Upraszczanie"), Num(0.6, 0, 10, 1, 0.2))
        self.add("min_area", tr("Pomiń mniejsze niż"), Num(4, 0, 1e5, 0, 5, " px²"))
        self.add("delete", "", QCheckBox(tr("Usuń obraz po trasowaniu")))
        self.info = QLabel()
        self.extra.addWidget(self.info)
        self.tm = QTimer(self)
        self.tm.setSingleShot(True)
        self.tm.timeout.connect(self._calc)
        for w in self.f.values():
            on_change(w, lambda: self.tm.start(120))
        self._calc()

    def _calc(self):
        kw = {k: self.val(k) for k in ("threshold", "cutoff", "smooth", "min_area", "simplify")}
        self.view.rings = raster.trace(self.shape.p, **kw)
        self.info.setText(tr("Konturów: {a}", a=len(self.view.rings)))
        self.view.update()


def parse_range(text: str) -> list[float]:
    """'10, 20, 30' albo '10-100/5' (od-do/liczba kroków)."""
    out = []
    for part in text.replace(";", " ").split():
        part = part.strip(",")
        if "/" in part:
            r, n = part.split("/")
            a, b = (float(v.replace(",", ".")) for v in r.split("-"))
            out += [round(float(v), 3) for v in np.linspace(a, b, max(2, int(n)))]
        else:
            out += [float(v) for v in part.split(",") if v]
    if not out or min(out) <= 0:
        raise ValueError(tr("Podaj liczby większe od zera, np. 10-100/5 albo 10 20 30."))
    return out


def material_test(win):
    d = win.settings.device
    knob = d.kind == "m2" and d.m2_power == "knob"
    f = Form(win, tr("Test materiału"), tr("Siatka pól o różnej prędkości i mocy. Zakres wpisz jako "
             "od-do/liczba (np. 50-300/6) albo jako listę wartości oddzielonych spacją.")
             + (" " + tr("Moc ustaw pokrętłem na maszynie, siatka zmienia tylko prędkość.") if knob else ""), tr("Utwórz"))
    gcc = d.kind == "gcc"                                 # 16 pisaków: 15 pól i opisy
    f.add("speeds", tr("Prędkości [%]") if gcc else tr("Prędkości [mm/s]"), QLineEdit("10-50/5" if gcc else "50-300/6"))
    f.add("powers", tr("Moce [%]"), QLineEdit("20-60/3" if gcc else "50" if knob else "10-60/6"))
    f.add("mode", tr("Rodzaj"), Combo({"fill": tr("wypełnienie"), "line": tr("linia (cięcie)")}))
    f.add("interval", tr("Odstęp linii"), Num(0.1, 0.01, 5, 3, 0.01, " mm"))
    f.add("passes", tr("Przejścia"), Int(1, 1, 50))
    f.add("size", tr("Rozmiar pola"), Num(8, 1, 200, 1, 1, " mm"))
    f.add("gap", tr("Odstęp pól"), Num(2, 0, 100, 1, 1, " mm"))
    f.add("label_power", tr("Moc opisów"), Num(15, 0, 100, 0, 1, " %"))
    while f.ask():
        try:
            from ..core.ops import material_test as make
            kw = {k: f.val(k) for k in f.f}
            kw["speeds"], kw["powers"] = parse_range(kw["speeds"]), parse_range(kw["powers"])
            if max(kw["powers"]) > 100:
                raise ValueError(tr("Moc nie może przekraczać 100 %."))
            if gcc:
                kw.update(k=d.max_speed / 100, unit="%")
            return make(**kw)
        except ValueError as e:
            warn(win, str(e))


def interval_test(win):
    f = Form(win, tr("Test odstępu linii"), ok=tr("Utwórz"))
    f.add("iv", tr("Odstępy [mm]"), QLineEdit("0.05-0.2/7"))
    f.add("speed", tr("Prędkość"), SpeedNum(win.settings.device, 200))
    f.add("power", tr("Moc"), Num(20, 1, 100, 0, 1, " %"))
    while f.ask():
        try:
            from ..core.ops import interval_test as make
            return make(parse_range(f.val("iv")), f.val("speed"), f.val("power"))
        except ValueError as e:
            warn(win, str(e))


def qr_dialog(win):
    f = Form(win, tr("Kod QR"), ok=tr("Utwórz"))
    f.add("text", tr("Treść / adres"), QLineEdit("https://"))
    f.add("size", tr("Rozmiar"), Num(30, 2, 1000, 1, 1, " mm"))
    f.add("level", tr("Odporność na uszkodzenia"), Combo({"l": "7 %", "m": "15 %", "q": "25 %", "h": "30 %"}, "m"))
    if f.ask() and f.val("text"):
        return {k: f.val(k) for k in f.f}


def variables_dialog(win, doc):
    v = doc.variables
    f = Form(win, tr("Pola zmienne"), tr("W tekstach używaj {serial:4}, {data:%d.%m.%Y}, {czas:%H:%M}, {csv:1}."))
    f.add("serial", tr("Bieżący numer"), Int(v["serial"], 0, 999999999))
    f.add("serial_inc", tr("Zwiększaj o"), Int(v["serial_inc"], -1000, 1000))
    f.add("row", tr("Bieżący wiersz CSV (od 0)"), Int(v["row"], 0, 1000000))
    f.add("auto", "", QCheckBox(tr("Po uruchomieniu zadania przejdź do następnego")))
    f.f["auto"].setChecked(bool(v.get("auto")))
    data = {"csv": v.get("csv") or []}
    lab = QLabel(tr("Wierszy CSV: {a}", a=len(data['csv'])))

    def load():
        fn, _ = QFileDialog.getOpenFileName(win, tr("Plik CSV"), "", "CSV (*.csv *.txt)")
        if not fn:
            return
        import csv
        raw = open(fn, "rb").read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1250", "replace")
        delim = ";" if text[:2000].count(";") >= text[:2000].count(",") and ";" in text else ","
        data["csv"] = [r for r in csv.reader(text.splitlines(), delimiter=delim) if r]
        lab.setText(tr("Wierszy CSV: {a}", a=len(data['csv'])))
    f.extra.addWidget(row(button(tr("Wczytaj CSV..."), fn=load), lab, stretch=True))
    if f.ask():
        v.update({k: f.val(k) for k in f.f}, csv=data["csv"])
        return True


def optimize_dialog(win, doc):
    o = doc.optimize
    f = Form(win, tr("Optymalizacja cięcia"))
    for k, t in (("inner_first", tr("Najpierw kształty wewnętrzne")),
                 ("reduce_travel", tr("Skracaj przejazdy")), ("best_start", tr("Wybieraj najlepszy punkt startu")),
                 ("chain", tr("Łącz stykające się linie")), ("remove_overlaps", tr("Usuwaj nakładające się linie")),
                 ("by_priority", tr("Uwzględniaj priorytet warstw"))):
        c = QCheckBox(t)
        c.setChecked(bool(o.get(k)))
        f.add(k, "", c)
    f.add("tolerance", tr("Dokładność krzywych"), Num(o.get("tolerance", 0.02), 0.002, 0.5, 3, 0.01, " mm"))
    if f.ask():
        o.update({k: f.val(k) for k in f.f})
        return True


# ------------------------------------------------------------ print & cut
class PrintCutDialog(QDialog):
    """Dwa znaczniki: wskazane w projekcie i odczytane z pozycji głowicy."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(tr("Drukuj i tnij"))
        self.setWindowFlag(Qt.WindowType.Tool, True)
        v = QVBoxLayout(self)
        t = QLabel(tr("1. Wskaż w projekcie dwa znaczniki.\n2. Najedź głowicą na pierwszy znacznik na "
                   "wydruku i zapisz pozycję, potem na drugi.\n3. Włącz dopasowanie i uruchom zadanie."))
        v.addWidget(t)
        self.lab = {}
        for i in (0, 1):
            self.lab["d", i], self.lab["m", i] = QLabel("—"), QLabel("—")
            v.addWidget(row(QLabel(tr("<b>Znacznik {a}</b>  projekt:", a=i + 1)), self.lab["d", i],
                            button(tr("Wskaż"), fn=lambda i=i: self.pick(i)), QLabel(tr("  maszyna:")),
                            self.lab["m", i], button(tr("Zapisz pozycję"), fn=lambda i=i: self.mark(i)),
                            stretch=True))
        self.sc = QCheckBox(tr("Dopasuj też skalę"))
        self.sc.setChecked(win.pnc.get("scale", True))
        self.on = QCheckBox(tr("Dopasowanie włączone"))
        self.on.setChecked(win.pnc.get("on", False))
        self.res = QLabel()
        v.addWidget(self.sc)
        v.addWidget(self.on)
        v.addWidget(self.res)
        self.sc.toggled.connect(self.upd)
        self.on.toggled.connect(self.upd)
        self._i = None
        win.canvas.point_picked.connect(self._picked)
        self.upd()

    def pick(self, i):
        self._i = i
        self.win.canvas.set_tool("pick")

    def _picked(self, x, y):
        if self._i is not None:
            self.win.pnc["d", self._i] = (x, y)
            self._i = None
            self.win.canvas.set_tool("select")
            self.upd()

    def mark(self, i):
        last = self.win.machine.last
        if not self.win.machine.is_connected or "x" not in last:
            warn(self, tr("Nieznana pozycja głowicy - połącz się ze sterownikiem."))
            return
        d = self.win.settings.device
        # wskaźnik laserowy bywa przesunięty względem wiązki
        self.win.pnc["m", i] = d.from_machine(last["x"] + d.head_dx, last["y"] + d.head_dy)
        self.upd()

    def upd(self, *_):
        c = self.win.pnc
        c["scale"], c["on"] = self.sc.isChecked(), self.on.isChecked()
        for k, la in self.lab.items():
            if k in c:
                x, y = self.win.settings.device.to_machine(*c[k])
                la.setText(f"X {x:.2f}  Y {y:.2f}")
        try:
            m = self.win.pnc_matrix(force=True)
        except ValueError as e:
            self.res.setText(str(e))
            return
        if m:
            import math
            self.res.setText(tr("Obrót {a:.3f}°, skala {b:.5f}", a=math.degrees(math.atan2(-m[1], m[0])), b=math.hypot(m[0], m[1])))
        else:
            self.res.setText(tr("Zaznacz wszystkie cztery punkty."))


# ------------------------------------------------------------ kamera
def board_pdf(path: str) -> None:
    """Szachownica do pomiaru obiektywu, A4 poziomo, pola 25 mm."""
    w = QPdfWriter(path)
    w.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Landscape, QMarginsF(0, 0, 0, 0)))
    w.setResolution(300)
    w.setTitle(tr("Plansza do korekcji obiektywu"))
    p = QPainter(w)
    k = 300 / 25.4
    nx, ny = lens_.BOARD[0] + 1, lens_.BOARD[1] + 1
    x0, y0 = (297 - 25 * nx) / 2, (210 - 25 * ny) / 2
    for i in range(nx):
        for j in range(ny):
            if (i + j) % 2 == 0:
                p.fillRect(QRectF((x0 + 25 * i) * k, (y0 + 25 * j) * k, 25 * k, 25 * k), QColor("black"))
    f = p.font()
    f.setPixelSize(int(3 * k))
    p.setFont(f)
    p.setPen(QColor("#777"))
    p.drawText(QRectF(0, 201 * k, 297 * k, 5 * k), Qt.AlignmentFlag.AlignCenter,
               tr("LaserPilot: plansza do korekcji obiektywu. Skala wydruku nie ma znaczenia. Przyklej ją na płaską, sztywną płytę."))
    p.end()


class CameraDialog(QDialog):
    """Podgląd z kamery i kalibracja przez wskazanie czterech znanych punktów stołu."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(tr("Kamera"))
        self.resize(900, 760)
        self.cap = None
        self.frame = None
        self.pts = []
        self.shots, self._last, self._job, self._pool = [], None, None, None
        d = win.settings.device
        self.lens = lens_.Lens.from_dict(d.cam_lens)
        v = QVBoxLayout(self)
        self.idx = Int(max(0, d.cam_index), 0, 9)
        v.addWidget(row(QLabel(tr("Kamera nr")), self.idx, button(tr("Włącz"), "camera", self.open),
                        button(tr("Kalibruj"), fn=self.calib),
                        button(tr("Nałóż na stół"), fn=self.overlay),
                        button(tr("Usuń nakładkę"), fn=self.clear), stretch=True))
        self.info = QLabel(tr("Włącz kamerę. Przed pierwszym użyciem wykonaj kalibrację: na stole muszą "
                           "być widoczne cztery znaczniki w znanych miejscach. Jeśli kamera wygina proste linie, "
                           "zrób najpierw korekcję obiektywu na dole okna."))
        self.info.setWordWrap(True)
        v.addWidget(self.info)
        self.img = QLabel()
        self.img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img.setMinimumSize(640, 440)
        self.img.setStyleSheet("background:#222")
        self.img.mousePressEvent = self._click
        v.addWidget(self.img, 1)
        m = min(50.0, d.width / 5, d.height / 5)
        self.marks = [(m, m), (d.width - m, m), (d.width - m, d.height - m), (m, d.height - m)]
        self.f = []
        r = []
        for i, (x, y) in enumerate(self.marks):
            a, b = Num(x, 0, 10000, 1, 1), Num(y, 0, 10000, 1, 1)
            self.f.append((a, b))
            r += [QLabel(f"{i + 1}: X"), a, QLabel("Y"), b]
        v.addWidget(row(*r))
        v.addWidget(row(button(tr("Wstaw znaczniki do projektu"), fn=self.insert),
                        QLabel(tr("Współrzędne maszyny czterech znaczników")), stretch=True))
        self.box = QGroupBox(tr("Korekcja obiektywu szerokokątnego"))
        b = QVBoxLayout(self.box)
        self.b_scan = button(tr("Zbieraj zdjęcia planszy"), fn=self.scan, tip=tr(
            "Program sam robi zdjęcie, gdy plansza leży nieruchomo w nowym miejscu, i potwierdza je dźwiękiem."))
        self.b_scan.setCheckable(True)
        self.b_calc = button(tr("Oblicz korekcję"), fn=self.fit_lens)
        self.b_drop = button(tr("Usuń korekcję"), fn=self.drop_lens)
        self.flat = QCheckBox(tr("obraz po korekcji"))
        self.flat.setChecked(self.lens is not None)
        self.flat.toggled.connect(lambda: self.frame is not None and self.set_frame(self.frame))
        b.addWidget(row(button(tr("Plansza do druku..."), fn=self.save_board), self.b_scan, self.b_calc, self.b_drop,
                        self.flat, stretch=True))
        self.lens_info = QLabel()
        self.lens_info.setWordWrap(True)
        b.addWidget(self.lens_info)
        v.addWidget(self.box)
        self._lens_state()
        self.tm = QTimer(self)
        self.tm.setInterval(80)
        self.tm.timeout.connect(self._grab)

    def open(self):
        import cv2
        self._close()
        self.cap = cv2.VideoCapture(self.idx.value(), cv2.CAP_DSHOW)
        if not self.cap.isOpened():
            self._close()
            warn(self, tr("Nie można otworzyć tej kamery."))
            return
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 3840)       # sterownik wybierze najwyższą dostępną
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 2160)
        self.win.settings.device.cam_index = self.idx.value()
        self.tm.start()

    def _close(self):
        self.tm.stop() if hasattr(self, "tm") else None
        if self.cap:
            self.cap.release()
        self.cap = None
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
        self._pool = self._job = None

    def _grab(self):
        ok, fr = self.cap.read()
        if ok:
            self.set_frame(fr)
            self._look(fr)

    def _view(self, w: int, h: int):
        """Obraz idealny -> okno w x h, gdy pokazujemy obraz po korekcji."""
        if self.lens is None or not self.flat.isChecked():
            return None
        a, b = self.lens.size
        return np.diag([w / a, h / b, 1.0]) @ self.lens.view()

    def _shown(self, pts, w, h):
        """Punkty zdjęcia -> piksele okna w x h."""
        fh, fw = self.frame.shape[:2]
        M = self._view(w, h)
        if M is None:
            return np.asarray(pts, float).reshape(-1, 2) * (w / fw, h / fh)
        q = self.lens.ideal(np.asarray(pts, float).reshape(-1, 2) * (self.lens.size[0] / fw, self.lens.size[1] / fh))
        return np.nan_to_num(q * M[0, 0] + M[:2, 2], nan=-1e4)

    def set_frame(self, fr):
        self.frame = fr
        h, w = fr.shape[:2]
        k = min(self.img.width() / w, self.img.height() / h)
        pw, ph = max(1, int(w * k)), max(1, int(h * k))
        M = self._view(pw, ph)
        if M is not None:
            fr = self.lens.warp(fr, M, (pw, ph), (34, 34, 34))
            h, w = fr.shape[:2]
        im = QImage(fr.data, w, h, 3 * w, QImage.Format.Format_BGR888)
        pm = QPixmap.fromImage(im).scaled(pw, ph, Qt.AspectRatioMode.IgnoreAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation)
        q = QPainter(pm)
        if self.b_scan.isChecked() and self.shots:
            q.setPen(QPen(QColor("#2fbf5b"), 4))
            q.drawPoints([QPointF(*c) for c in self._shown(np.concatenate(self.shots), pw, ph)])
        if self.pts:
            q.setPen(QPen(QColor("#ff2a2a"), 2))
            for i, c in enumerate(self._shown(self.pts, pw, ph)):
                c = QPointF(*c)
                q.drawEllipse(c, 8, 8)
                q.drawText(c + QPointF(10, -10), str(i + 1))
        q.end()
        self.img.setPixmap(pm)

    # ---- korekcja obiektywu
    def save_board(self):
        fn, _ = QFileDialog.getSaveFileName(self, tr("Zapisz planszę"), "plansza-kamery.pdf", "PDF (*.pdf)")
        if fn:
            board_pdf(fn)
            self.lens_info.setText(tr("Plansza zapisana. Wydrukuj ją i przyklej na płaską, sztywną płytę."))

    def _lens_state(self):
        n = len(self.shots)
        self.b_calc.setEnabled(n >= lens_.MIN_SHOTS)
        self.b_drop.setEnabled(self.lens is not None)
        self.flat.setEnabled(self.lens is not None)
        if self.b_scan.isChecked() or n:
            size = self.frame.shape[1::-1] if self.frame is not None else (1, 1)
            self.lens_info.setText(tr(
                "Zdjęcia: {n} z {m}, pokryte {p:.0f} % obrazu. Kładź planszę w różnych miejscach, także przy brzegach "
                "i w rogach obrazu, czasem lekko pochyloną. Za każdym razem poczekaj na dźwięk.",
                n=n, m=lens_.GOOD_SHOTS, p=100 * lens_.coverage(self.shots, size)))
        elif self.lens is not None:
            self.lens_info.setText(tr("Korekcja jest włączona, średni błąd {e:.2f} piksela. Po przestawieniu kamery "
                                      "powtórz tylko „Kalibruj”, a po zmianie obiektywu lub ostrości także korekcję.",
                                      e=self.lens.rms))
        else:
            self.lens_info.setText(tr("Potrzebna tylko wtedy, gdy proste krawędzie stołu wychodzą na obrazie wygięte. "
                                      "Wydrukuj planszę, włącz kamerę i zbierz kilkanaście zdjęć planszy."))

    def scan(self):
        if self.b_scan.isChecked():
            if self.frame is None:
                self.b_scan.setChecked(False)
                warn(self, tr("Najpierw włącz kamerę."))
                return
            self.shots, self._last = [], None
            self.flat.setChecked(False)
        self._lens_state()

    def _look(self, fr):
        """Szuka planszy w osobnym wątku, żeby podgląd się nie zacinał."""
        if self._job is not None and self._job[0].done():
            job, size = self._job
            self._job = None
            if self.b_scan.isChecked() and not job.exception():
                self._seen(job.result(), size)
        if self.b_scan.isChecked() and self._job is None:
            self._pool = self._pool or ThreadPoolExecutor(1)
            self._job = self._pool.submit(lens_.find_board, fr.copy()), fr.shape[1::-1]

    def _seen(self, c, size):
        last, self._last = self._last, c
        if c is None or last is None or np.hypot(*(c - last).T).max() > 0.002 * max(size):
            return                                       # plansza jeszcze się rusza
        if lens_.is_new(c, self.shots, size):
            self.shots.append(c)
            QApplication.beep()
            if len(self.shots) >= lens_.GOOD_SHOTS and lens_.coverage(self.shots, size) > 0.6:
                self.fit_lens()
            else:
                self._lens_state()

    def fit_lens(self):
        size = self.frame.shape[1::-1]
        self.b_scan.setChecked(False)
        self.box.setEnabled(False)
        shots = list(self.shots)
        try:
            new = self.win.background(tr("Liczę korekcję obiektywu..."), lambda: lens_.solve(shots, size))
        except ValueError:
            self._lens_state()
            self.lens_info.setText(tr("Z tych zdjęć nie da się policzyć korekcji. Zbierz je jeszcze raz: plansza musi być "
                                      "płaska i leżeć także przy brzegach obrazu."))
            return
        finally:
            self.box.setEnabled(True)
        part = lens_.coverage(shots, size)
        self._set_lens(new)
        text = tr("Korekcja zapisana, średni błąd {e:.2f} piksela. Teraz kliknij „Kalibruj” i wskaż cztery znaczniki.",
                  e=new.rms)
        if new.rms > 1.0:
            text += " " + tr("Błąd jest duży, więc plansza mogła być pofalowana albo zdjęcia poruszone. Lepiej zbierz je ponownie.")
        elif part < 0.5:
            text += " " + tr("Plansza nie leżała przy brzegach obrazu, dlatego tam korekcja może być niedokładna.")
        self.lens_info.setText(text)

    def drop_lens(self):
        if ask(self, tr("Korekcja obiektywu"), tr("Usunąć korekcję obiektywu? Cztery punkty trzeba będzie wskazać od nowa.")):
            self._set_lens(None)

    def _set_lens(self, new):
        """Zmiana korekcji unieważnia wskazane punkty stołu."""
        d = self.win.settings.device
        self.lens, self.shots, self.pts, self._cal = new, [], [], False
        d.cam_lens = new.to_dict() if new else {}
        d.cam_h, d.cam_size = [], []
        self.win.settings.save()
        self.flat.setChecked(new is not None)
        self._lens_state()
        if self.frame is not None:
            self.set_frame(self.frame)

    def calib(self):
        if self.frame is None:
            warn(self, tr("Najpierw włącz kamerę."))
            return
        self.pts = []
        self._cal = True
        self.info.setText(tr("Kliknij na obrazie znacznik 1, potem 2, 3 i 4 (w kolejności z listy poniżej)."))

    _cal = False

    def _click(self, e):
        pm = self.img.pixmap()
        if not self._cal or self.frame is None or pm.isNull():
            return
        x = e.position().x() - (self.img.width() - pm.width()) / 2
        y = e.position().y() - (self.img.height() - pm.height()) / 2
        h, w = self.frame.shape[:2]
        if 0 <= x < pm.width() and 0 <= y < pm.height():
            M = self._view(pm.width(), pm.height())
            if M is None:
                x, y = x * w / pm.width(), y * h / pm.height()
            else:
                (x, y), = self.lens.raw([((x - M[0, 2]) / M[0, 0], (y - M[1, 2]) / M[1, 1])])
                x, y = x * w / self.lens.size[0], y * h / self.lens.size[1]
            self.pts.append((x, y))
            self.set_frame(self.frame)
        if len(self.pts) == 4:
            self._cal = False
            try:
                self.solve()
            except ValueError as err:
                self.info.setText(str(err))

    def solve(self):
        import cv2
        d = self.win.settings.device
        dst = [d.from_machine(a.value(), b.value()) for a, b in self.f]
        h, w = self.frame.shape[:2]
        size = self.lens.size if self.lens else (w, h)
        if not self._same_shape(size):
            raise ValueError(tr("Kamera daje teraz obraz o innych proporcjach niż przy korekcji obiektywu."))
        src = lens_.corrected(np.array(self.pts) * (size[0] / w, size[1] / h), self.lens)
        if not np.isfinite(src).all():
            raise ValueError(tr("Znacznik leży poza zasięgiem korekcji obiektywu. Ustaw go bliżej środka obrazu."))
        for q in (src, dst):
            if len(cv2.convexHull(np.array(q, np.float32))) != 4 or cv2.contourArea(
                    cv2.convexHull(np.array(q, np.float32))) < 100:
                raise ValueError(tr("Punkty muszą tworzyć czworokąt - powtórz kalibrację."))
        h = cv2.getPerspectiveTransform(np.array(src, np.float32), np.array(dst, np.float32))
        d.cam_h, d.cam_size = [float(v) for v in h.ravel()], [int(v) for v in size]
        self.win.settings.save()
        self.info.setText(tr("Kalibracja zapisana. „Nałóż na stół” pokaże obraz kamery pod projektem."))

    def _same_shape(self, size) -> bool:
        h, w = self.frame.shape[:2]
        return abs(w * size[1] / (h * size[0]) - 1) < 0.01

    def overlay(self):
        import cv2
        d = self.win.settings.device
        if self.frame is None or len(d.cam_h) != 9:
            warn(self, tr("Potrzebny jest obraz z kamery i wykonana kalibracja."))
            return
        fh, fw = self.frame.shape[:2]
        size = d.cam_size or (fw, fh)
        if not self._same_shape(size):
            warn(self, tr("Kamera daje teraz obraz o innych proporcjach niż przy kalibracji. Powtórz „Kalibruj”."))
            return
        k = min(4.0, 3000 / max(d.width, d.height))
        H = np.diag([k, k, 1.0]) @ np.array(d.cam_h).reshape(3, 3)
        w, h = int(d.width * k), int(d.height * k)
        if self.lens:
            a = self.lens.warp(self.frame, H, (w, h))
        else:
            H = H @ np.diag([size[0] / fw, size[1] / fh, 1.0])
            a = cv2.warpPerspective(self.frame, H, (w, h), borderValue=(255, 255, 255))
        self.win.canvas.camera = QPixmap.fromImage(
            QImage(a.data, w, h, 3 * w, QImage.Format.Format_BGR888).copy())
        self.win.canvas.update()

    def clear(self):
        self.win.canvas.camera = None
        self.win.canvas.update()

    def insert(self):
        from ..core.model import Shape
        d = self.win.settings.device
        out = []
        for a, b in self.f:
            x, y = d.from_machine(a.value(), b.value())
            out.append(Shape.path_shape(g.path_from_points([(x - 5, y), (x + 5, y)])
                                        + g.path_from_points([(x, y - 5), (x, y + 5)]),
                                        self.win.canvas.cur_layer))
        self.win.add_shapes(out)

    def done(self, r):
        self._close()
        super().done(r)

    def closeEvent(self, e):
        self._close()
        super().closeEvent(e)


