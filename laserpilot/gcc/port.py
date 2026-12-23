"""Wysyłanie zadania do lasera GCC: kolejka drukarki Windows (RAW), port LPT albo symulator.

Maszyna niczego nie odsyła. Program wie tylko, czy dane opuściły komputer."""
from __future__ import annotations

import ctypes
import re
import sys
import threading
import time

from ..core.devices import Device
from ..core.job import Aborted, LinkError
from ..i18n import tr
from .decode import DecodeError, decode

CHUNK = 16384
QUEUE_WAIT = 20.0                        # tyle czekamy, aż zadanie opuści kolejkę Windows [s]


# ---------------------------------------------------------------- bufor wydruku Windows
class _Info2(ctypes.Structure):
    _fields_ = ([(n, ctypes.c_wchar_p) for n in ("server", "name", "share", "port", "driver", "comment",
                                                 "location")]
                + [("devmode", ctypes.c_void_p)]
                + [(n, ctypes.c_wchar_p) for n in ("sep", "proc", "datatype", "params")]
                + [("security", ctypes.c_void_p)]
                + [(n, ctypes.c_uint32) for n in ("attributes", "priority", "defpriority", "start", "until",
                                                  "status", "jobs", "ppm")])


class _Doc(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("output", ctypes.c_wchar_p), ("datatype", ctypes.c_wchar_p)]


class Spooler:
    """Cienka warstwa na winspool.drv (podmieniana w testach)."""
    DELETE = 5

    def __init__(self):
        if sys.platform != "win32":
            raise LinkError(tr("Wysyłanie przez drukarkę działa tylko w systemie Windows."))
        d = self.d = ctypes.WinDLL("winspool.drv", use_last_error=True)
        h, dw, vp = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
        pdw = ctypes.POINTER(dw)
        for f, *a in (("OpenPrinterW", ctypes.c_wchar_p, ctypes.POINTER(h), vp), ("ClosePrinter", h),
                      ("StartDocPrinterW", h, dw, vp), ("EndDocPrinter", h), ("AbortPrinter", h),
                      ("WritePrinter", h, ctypes.c_char_p, dw, pdw),
                      ("GetJobW", h, dw, dw, vp, dw, pdw), ("SetJobW", h, dw, dw, vp, dw),
                      ("EnumPrintersW", dw, ctypes.c_wchar_p, dw, vp, dw, pdw, pdw)):
            getattr(d, f).argtypes = a
            getattr(d, f).restype = dw if f == "StartDocPrinterW" else ctypes.c_int

    def printers(self) -> list[tuple[str, str, str]]:
        need, n = ctypes.c_uint32(), ctypes.c_uint32()
        self.d.EnumPrintersW(6, None, 2, None, 0, ctypes.byref(need), ctypes.byref(n))
        buf = ctypes.create_string_buffer(max(1, need.value))
        if not self.d.EnumPrintersW(6, None, 2, buf, need.value, ctypes.byref(need), ctypes.byref(n)):
            return []
        a = ctypes.cast(buf, ctypes.POINTER(_Info2))
        return [(a[i].name or "", a[i].driver or "", a[i].port or "") for i in range(n.value)]

    def open(self, name: str):
        h = ctypes.c_void_p()
        if not self.d.OpenPrinterW(name, ctypes.byref(h), None):
            raise LinkError(tr("Nie można otworzyć drukarki „{a}” (błąd Windows {b}).", a=name,
                               b=ctypes.get_last_error()))
        return h

    def close(self, h) -> None:
        self.d.ClosePrinter(h)

    def start(self, h, title: str) -> int:
        return self.d.StartDocPrinterW(h, 1, ctypes.byref(_Doc(title, None, "RAW")))

    def write(self, h, data: bytes) -> bool:
        n = ctypes.c_uint32()
        return bool(self.d.WritePrinter(h, data, len(data), ctypes.byref(n))) and n.value == len(data)

    def end(self, h) -> bool:
        return bool(self.d.EndDocPrinter(h))

    def abort(self, h) -> None:
        self.d.AbortPrinter(h)

    def waiting(self, h, job: int) -> bool:
        """Czy zadanie jest jeszcze w kolejce."""
        need = ctypes.c_uint32()
        self.d.GetJobW(h, job, 1, None, 0, ctypes.byref(need))
        return need.value > 0

    def delete(self, h, job: int) -> None:
        self.d.SetJobW(h, job, 0, None, self.DELETE)


def list_printers() -> list[tuple[str, str, str]]:
    """(nazwa, sterownik, port) drukarek zainstalowanych w Windows."""
    try:
        return Spooler().printers()
    except (LinkError, OSError):
        return []


class PrinterPort:
    def __init__(self, name: str, spool=None):
        if not name:
            raise LinkError(tr("Wybierz drukarkę lasera GCC w ustawieniach urządzenia."))
        self.name, self.s, self.job = name, spool or Spooler(), 0
        self.s.close(self.s.open(name))          # samo sprawdzenie, niczego nie drukuje

    @property
    def title(self) -> str:
        return self.name

    def send(self, data: bytes, title: str, progress, abort) -> str:
        h = self.s.open(self.name)
        try:
            self.job = self.s.start(h, title)
            if not self.job:
                raise LinkError(tr("Windows nie przyjął zadania dla drukarki „{a}”.", a=self.name))
            for i in range(0, len(data), CHUNK):
                if abort.is_set():
                    self.s.abort(h)
                    raise Aborted()
                if not self.s.write(h, data[i:i + CHUNK]):
                    self.s.abort(h)
                    raise LinkError(tr("Nie udało się wysłać danych do drukarki „{a}”.", a=self.name))
                progress(min(i + CHUNK, len(data)), len(data))
            if not self.s.end(h):
                raise LinkError(tr("Nie udało się wysłać danych do drukarki „{a}”.", a=self.name))
            end = time.monotonic() + QUEUE_WAIT
            while self.s.waiting(h, self.job):
                if abort.wait(0.2):
                    self.s.delete(h, self.job)
                    raise Aborted()
                if time.monotonic() > end:
                    return tr("Zadanie nadal czeka w kolejce Windows. Przy dużym pliku to normalne. Jeśli to "
                              "trwa, sprawdź, czy laser jest włączony i podłączony.")
            self.job = 0
            return ""
        finally:
            self.s.close(h)

    def cancel(self) -> None:
        """Usuwa ostatnie zadanie, jeśli nie zdążyło opuścić kolejki."""
        if self.job:
            h = self.s.open(self.name)
            try:
                if self.s.waiting(h, self.job):
                    self.s.delete(h, self.job)
            finally:
                self.s.close(h)
            self.job = 0


class LptPort:
    def __init__(self, port: str):
        if not re.fullmatch(r"LPT[1-9]", port or ""):
            raise LinkError(tr("Wybierz port LPT w ustawieniach urządzenia."))
        self.title, self.path = port, rf"\\.\{port}"

    def send(self, data: bytes, title: str, progress, abort) -> str:
        try:
            with open(self.path, "wb", buffering=0) as f:
                i = 0
                while i < len(data):
                    if abort.is_set():
                        raise Aborted()
                    n = f.write(data[i:i + 1024])
                    if not n:
                        raise LinkError(tr("Port {a} nie przyjmuje danych. Sprawdź, czy laser jest "
                                           "włączony.", a=self.title))
                    i += n
                    progress(i, len(data))
        except OSError as e:
            raise LinkError(tr("Nie można zapisać do portu {a}: {e}", a=self.title, e=e)) from e
        return ""

    def cancel(self) -> None:
        pass


class SimPort:
    """Udaje maszynę: czyta zadanie tak jak ona i opisuje, co by wykonała."""

    def __init__(self, dev: Device):
        self.dev, self.jobs, self.title = dev, [], tr("Symulator GCC")

    def send(self, data: bytes, title: str, progress, abort) -> str:
        for i in range(0, len(data), CHUNK):
            if abort.is_set():
                raise Aborted()
            progress(min(i + CHUNK, len(data)), len(data))
        try:
            j = decode(data)
        except (DecodeError, ValueError) as e:
            raise LinkError(tr("Symulator GCC odrzucił zadanie: {e}", e=e)) from e
        self.jobs.append(j)
        b = j.bbox()
        x0 = 0.0 if j.relative else self.dev.gcc_x0
        pens = ", ".join(f"{n}: {j.speed[n - 1] / 10:g} % / {j.power[n - 1] / 10:g} %"
                         for n in sorted({q.pen for q in j.lines}))
        return tr("Symulator odebrał „{name}”: linie {n}, bloki rastra {r}, X {a:.1f}…{b:.1f}, "
                  "Y {c:.1f}…{d:.1f} mm, pisaki (prędkość / moc): {p}", name=j.name, n=len(j.lines),
                  r=len(j.rasters), a=b[0] - x0, b=b[2] - x0, c=b[1], d=b[3], p=pens or "-")

    def cancel(self) -> None:
        pass


def open_port(dev: Device):
    if dev.link == "sim":
        return SimPort(dev)
    return LptPort(dev.port) if dev.link == "lpt" else PrinterPort(dev.printer)


class GccLink:
    """Ta sama rola co RuidaLink, ale tylko w jedną stronę."""
    oneway = True
    streams = False

    def halt(self) -> None:
        """Maszyny GCC program nie zatrzyma."""

    def __init__(self, port, log=None):
        self.port, self.log = port, log or (lambda s: None)

    def handshake(self) -> dict:
        return {"model": "GCC LaserPro Spirit", "transport": self.port.title, "oneway": True}

    def send(self, cmds: list[bytes], progress=None, abort=None, title="LaserPilot") -> None:

        note = self.port.send(b"".join(cmds), title, progress or (lambda a, b: None),
                              abort or threading.Event())
        if note:
            self.log(note)

    def cancel(self) -> None:
        self.port.cancel()

    def close(self) -> None:
        pass
