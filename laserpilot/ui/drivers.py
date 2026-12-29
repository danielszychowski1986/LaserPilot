"""Zakładka „Sterownik Windows” w ustawieniach urządzenia: instalacja sterowników Windows dla wybranego lasera."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

from .. import usbdrivers as u
from ..i18n import tr
from .widgets import Combo, ask, button, row

ABOUT = {
    "ruida": tr("Potrzebny tylko przy połączeniu kablem USB. Przy połączeniu przez sieć niczego nie instaluj."),
    "grbl": tr("Zależy od układu USB na płytce. Podłącz ją i włącz, a program wskaże właściwy sterownik. Arduino Uno oraz "
               "płytki z STM32, ESP32-S3 i RP2040 zwykle działają bez instalowania czegokolwiek."),
    "m2": tr("Jeśli laser działa już na tym komputerze z K40 Whisperer albo LaserDRW, niczego nie instaluj. Klucz USB "
             "dołączony do lasera nie jest potrzebny."),
    "gcc": tr("Laser GCC jest dla Windows drukarką. Podłącz go i włącz, wybierz jego port i dodaj drukarkę. Jeśli przy "
              "porcie jest już drukarka lasera, na przykład z oryginalnego sterownika GCC, użyj jej.")}
WHAT = {"ftdi": tr("Ruida i część płytek GRBL"), "ch341ser": tr("większość płytek GRBL"),
        "cp210x": tr("część płytek GRBL, np. z ESP32"), "ch341par": tr("M2 Nano i pozostałe płytki z K40")}


class Worker(QObject):
    """Instalacja w osobnym wątku, żeby okno nie zamarło, gdy Windows czeka na zgodę."""
    step = Signal(int, int)
    done = Signal(bool, str)

    def run(self, fn) -> None:
        def go():
            try:
                ok, text = True, fn()
            except u.DriverError as e:
                ok, text = False, str(e)
            except Exception as e:       # noqa: BLE001 - wynik zawsze musi wrócić do okna
                ok, text = False, f"{type(e).__name__}: {e}"
            self.done.emit(ok, text)
        threading.Thread(target=go, name="sterownik", daemon=True).start()


class DriversTab(QWidget):
    printer_added = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.kind, self.busy, self.gcc = "ruida", False, False
        self.work = Worker()
        self.work.step.connect(self._step)
        self.work.done.connect(self._done)
        v = QVBoxLayout(self)
        self.about = self._label()
        v.addWidget(self.about)
        self.box, self.state, self.go = {}, {}, {}
        for d in u.DRIVERS.values():
            b = QGroupBox(f"{d.name}: {WHAT[d.id]}")
            h = QHBoxLayout(b)
            self.state[d.id] = self._label()
            self.go[d.id] = button(tr("Zainstaluj"), fn=lambda d=d: self.install(d))
            h.addWidget(self.state[d.id], 1)
            h.addWidget(self.go[d.id])
            h.addWidget(button(tr("Strona producenta"), fn=lambda d=d: QDesktopServices.openUrl(QUrl(d.page))))
            self.box[d.id] = b
            v.addWidget(b)
        self.pbox = QGroupBox(tr("Drukarka lasera"))
        h = QHBoxLayout(self.pbox)
        self.port = Combo([])
        self.padd = button(tr("Dodaj drukarkę"), fn=self.add_printer)
        h.addWidget(QLabel(tr("Port")))
        h.addWidget(self.port, 1)
        h.addWidget(self.padd)
        v.addWidget(self.pbox)
        self.bar = QProgressBar()
        self.bar.hide()
        v.addWidget(self.bar)
        self.msg = self._label()
        v.addWidget(self.msg)
        v.addStretch()
        self.again = button(tr("Sprawdź ponownie"), fn=self.refresh)
        v.addWidget(row(self.again, stretch=True))

    @staticmethod
    def _label() -> QLabel:
        la = QLabel()
        la.setWordWrap(True)
        la.setTextFormat(Qt.TextFormat.PlainText)
        return la

    def load(self, kind: str) -> None:
        self.kind = kind
        if not self.busy:
            self.msg.clear()
        self.refresh()

    def refresh(self) -> None:
        self.about.setText(ABOUT[self.kind])
        devices, need = u.usb_devices(), u.FOR[self.kind]
        for k, b in self.box.items():
            b.setVisible(k in need)
            if k not in need:
                continue
            d = u.DRIVERS[k]
            have, st = u.installed(d), u.state(d, devices)
            text = {"none": tr("Laser jest podłączony, ale nie ma sterownika. Zainstaluj go."),
                    "bad": tr("Laser jest podłączony, ale Windows zgłasza problem ze sterownikiem. Zainstaluj go ponownie."),
                    "libusb": tr("Laser ma już sterownik z K40 Whisperer i LaserPilot z nim działa. Niczego nie "
                                 "instaluj."),
                    "ok": tr("Laser jest podłączony i ma sterownik.")}.get(st, "")
            if not text:
                text = (tr("Zainstalowany (wersja {a}). Żadne urządzenie z tym układem nie jest teraz podłączone.", a=have)
                        if have else tr("Niezainstalowany. Żadne urządzenie z tym układem nie jest teraz podłączone."))
            self.state[k].setText(text)
            self.go[k].setText(tr("Zainstaluj ponownie") if have else tr("Zainstaluj"))
        self.pbox.setVisible(self.kind == "gcc")
        if self.kind == "gcc":
            old = self.port.key() if self.port.count() else None
            self.port.clear()
            for p, name in u.printer_ports():
                self.port.addItem(tr("{a} (drukarka {b})", a=p, b=name) if name else p, p)
            if old is not None and self.port.findData(old) >= 0:
                self.port.set(old)
            self.padd.setEnabled(self.port.count() > 0 and not self.busy)

    # ------------------------------------------------------------ instalacja
    def install(self, d: u.Driver) -> None:
        if self.busy:
            return
        text = tr("Zainstalować w Windows sterownik {a} {b} firmy {c}?", a=d.name, b=d.version, c=d.maker) + "\n\n"
        if u.state(d) == "libusb":
            text = tr("Laser ma już sterownik z K40 Whisperer. Nowy go zastąpi i K40 Whisperer przestanie widzieć laser.") \
                + "\n\n" + text
        if u.local(d) is None and d.url:
            text += tr("Program pobierze go z serwera Microsoftu ({a:.1f} MB).", a=d.size / 1e6) + " "
        if d.id == "ftdi":
            text += tr("Licencja FTDI pozwala używać go tylko z oryginalnymi układami FTDI. Z podróbką może nie działać "
                       "albo ją uszkodzić. Instalując, akceptujesz tę licencję.") + " "
        text += tr("Windows poprosi o zgodę administratora.")
        if ask(self, tr("Sterownik Windows"), text, tr("Zainstaluj")):
            hwnd = int(self.window().winId())
            self._start(lambda: u.install(d, hwnd, self.work.step.emit))

    def add_printer(self) -> None:
        port = self.port.key() if self.port.count() else ""
        if self.busy or not port:
            return
        if ask(self, tr("Drukarka lasera"), tr(
                "Dodać w Windows drukarkę „{a}” na porcie {b}? Wybierz port lasera, a nie zwykłej drukarki, bo zadania "
                "zadrukują stos kartek. Windows poprosi o zgodę administratora.", a=u.PRINTER, b=port), tr("Dodaj")):
            hwnd = int(self.window().winId())
            self._start(lambda: u.add_printer(port, hwnd), gcc=True)

    def _start(self, fn, gcc=False) -> None:
        self.gcc = gcc
        self._lock(True)
        self.msg.setText(tr("Trwa instalacja. Jeśli Windows pyta o zgodę, potwierdź ją."))
        self.work.run(fn)

    def _lock(self, on: bool) -> None:
        self.busy = on
        for w in (*self.go.values(), self.padd, self.again):
            w.setEnabled(not on)
        self.bar.setRange(0, 0)
        self.bar.setVisible(on)

    def _step(self, a: int, b: int) -> None:
        self.bar.setRange(0, 0 if a >= b else b)
        self.bar.setValue(a)

    def _done(self, ok: bool, text: str) -> None:
        self._lock(False)
        self.refresh()
        if ok and self.gcc:
            self.printer_added.emit(text)
            text = tr("Dodano drukarkę „{a}”. Program już ją wybrał, kliknij Zapisz.", a=text)
        self.msg.setText(text)
