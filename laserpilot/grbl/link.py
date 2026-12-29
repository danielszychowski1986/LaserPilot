"""Rozmowa z GRBL 1.1: linie z potwierdzeniem, liczenie zajętego bufora, znaki czasu rzeczywistego.

Opis protokołu: https://github.com/gnea/grbl/tree/master/doc/markdown
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque

from ..core.devices import Device
from ..core.job import Aborted, LinkError
from ..i18n import tr
from ..ruida.transport import TcpTransport

HOLD, RESUME, RESET, JOG_CANCEL = b"!", b"~", b"\x18", b"\x85"
POLL = 0.2                               # odstęp pytań o stan podczas pracy [s]
SILENCE = 6.0                            # tyle bez żadnej odpowiedzi oznacza utratę połączenia [s]
# układy USB spotykane w płytkach GRBL; FTDI pominięto celowo, bo ma go też Ruida
USB_IDS = (0x1A86, 0x2341, 0x2A03, 0x10C4, 0x0483, 0x303A, 0x2E8A)
NO_PORT = tr("Nie znaleziono lasera na USB. Sprawdź kabel i zasilanie. Na nowym komputerze zainstaluj sterownik: Laser → "
             "Zainstaluj sterownik lasera. Jeśli laser ma już port COM, wybierz go w ustawieniach urządzenia.")

ERRORS = {
    2: tr("zły format liczby"), 3: tr("nieznane polecenie $"), 5: tr("bazowanie jest wyłączone w ustawieniach ($22)"),
    8: tr("maszyna musi stać, żeby to wykonać"), 9: tr("maszyna jest zablokowana alarmem"),
    10: tr("granice programowe wymagają włączonego bazowania"), 11: tr("za długa linia"),
    13: tr("otwarte drzwi bezpieczeństwa"), 15: tr("ruch wychodzi poza zakres maszyny"),
    17: tr("tryb lasera wymaga wyjścia PWM"), 20: tr("sterownik nie zna tego polecenia"),
    22: tr("brak prędkości"), 33: tr("nieprawidłowy cel ruchu")}
ALARMS = {
    1: tr("zadziałała krańcówka"), 2: tr("ruch wychodzi poza pole robocze"),
    3: tr("zatrzymanie w trakcie ruchu, pozycja mogła zostać utracona"), 4: tr("błąd sondy"), 5: tr("błąd sondy"),
    6: tr("bazowanie przerwane"), 7: tr("bazowanie przerwane otwarciem drzwi"),
    8: tr("bazowanie: krańcówka nie puściła"), 9: tr("bazowanie: nie znaleziono krańcówki"),
    10: tr("bazowanie: nie znaleziono drugiej krańcówki")}


def error_text(code: str) -> str:
    n = int(code) if code.isdigit() else 0
    return tr("błąd GRBL {a}: {b}", a=code, b=ERRORS.get(n, tr("polecenie odrzucone")))


def alarm_text(code: str) -> str:
    if code == "?":
        return tr("maszyna czeka na bazowanie albo odblokowanie")
    n = int(code) if code.isdigit() else 0
    return tr("alarm GRBL {a}: {b}", a=code, b=ALARMS.get(n, tr("maszyna się zatrzymała")))


def find_port() -> str:
    """Jedyny port, który wygląda na płytkę GRBL. Niczego nie otwiera."""
    from serial.tools import list_ports
    c = [i.device for i in list_ports.comports() if i.vid in USB_IDS]
    if not c:
        raise LinkError(NO_PORT)
    if len(c) != 1:
        raise LinkError(tr("Nie wykryto jednoznacznie sterownika na USB. Wybierz port COM w ustawieniach "
                           "urządzenia."))
    return c[0]


class SerialTransport:
    """Port COM płytki. Czas oczekiwania portu jest stały: każda jego zmiana przestawia cały port w Windows."""
    boots = True                         # otwarcie portu zwykle uruchamia płytkę od nowa

    def __init__(self, port: str, ser):
        self.name, self.ser = f"USB {port}", ser

    def write(self, data: bytes) -> None:
        try:
            self.ser.write(data)
        except OSError as e:
            raise LinkError(tr("Błąd zapisu USB: {e}", e=e)) from e

    def read(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        try:
            while True:
                if a := self.ser.read(self.ser.in_waiting or 1):
                    return a
                if time.monotonic() >= end:
                    return b""
        except (OSError, TypeError) as e:
            raise LinkError(tr("Błąd odczytu USB: {e}", e=e)) from e

    def close(self) -> None:
        try:
            self.ser.close()
        except OSError:
            pass


def open_transport(dev: Device):
    if dev.link == "tcp":
        t = TcpTransport(dev.host, dev.tcp_port)
        t.boots = False
        return t
    import serial
    port = dev.port or find_port()
    try:
        return SerialTransport(port, serial.Serial(port, dev.baud, timeout=0.02, write_timeout=5))
    except (OSError, ValueError) as e:
        raise LinkError(tr("Nie można otworzyć portu {port}. Sprawdź, czy nie używa go inny program. ({e})",
                           port=port, e=e)) from e


class GrblLink:
    oneway = False
    streams = True                       # zadanie płynie przez cały czas pracy, komputer musi zostać włączony

    def __init__(self, transport, dev: Device, log=None):
        self.t, self.dev, self.log = transport, dev, log or (lambda s: None)
        self._lock = threading.Lock()
        self._buf = b""
        self.settings: dict[int, float] = {}
        self.version, self.rx = "", 127
        self.wco = (0.0, 0.0, 0.0)
        self.pos = (0.0, 0.0, 0.0)
        self.state, self.alarm = "", ""
        self.streaming = self.homing = False

    # -------------------------------------------------------- linie
    def _write(self, data: bytes) -> None:
        with self._lock:                 # pauza i STOP przychodzą z wątku okna
            self.t.write(data)

    def _line(self, timeout: float) -> str | None:
        end = time.monotonic() + timeout
        while b"\n" not in self._buf:
            left = end - time.monotonic()
            if left <= 0:
                return None
            self._buf += self.t.read(left)
        a, self._buf = self._buf.split(b"\n", 1)
        return a.decode("ascii", "replace").strip()

    def _note(self, s: str) -> bool:
        """Wiadomości, które przychodzą same z siebie. True = to nie jest odpowiedź na polecenie."""
        if s.startswith("<") and s.endswith(">"):
            self._status(s)
        elif s.startswith("ALARM:"):
            self.alarm, self.state = s[6:], "Alarm"
            self.log(alarm_text(self.alarm))
        elif m := re.match(r"(?i)grbl ?(?:hal)? ?v?(\d+\.\d+\w*)", s):
            self.version = m[1]
        elif s.startswith("[MSG:"):
            self.log("GRBL: " + s[5:].rstrip("]"))
        else:
            return False
        return True

    def _status(self, s: str) -> None:
        f = s[1:-1].split("|")
        self.state = f[0]
        if not self.state.startswith("Alarm"):
            self.alarm = ""
        v = {k: x for k, _, x in (p.partition(":") for p in f[1:])}

        def xyz(t):
            a = [float(x) for x in t.split(",")]
            return tuple((a + [0.0, 0.0, 0.0])[:3])
        try:
            if "WCO" in v:
                self.wco = xyz(v["WCO"])
            if "WPos" in v:
                self.pos = xyz(v["WPos"])
            elif "MPos" in v:
                self.pos = tuple(a - b for a, b in zip(xyz(v["MPos"]), self.wco))
        except ValueError:
            pass

    def command(self, text: str, timeout: float = 3.0, abort=None) -> list[str]:
        """Jedna linia i odpowiedź na nią."""
        self._write(text.encode("ascii", "replace") + b"\n")
        out, end = [], time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            if abort is not None and abort.is_set():
                raise Aborted()
            s = self._line(min(left, 0.1))
            if not s:
                continue
            if s == "ok":
                return out
            if s.startswith("error:"):
                raise LinkError(error_text(s[6:]))
            if s.startswith("ALARM:"):
                self._note(s)
                raise LinkError(alarm_text(s[6:]))
            if not self._note(s):
                out.append(s)
        raise LinkError(tr("Sterownik nie odpowiada (brak potwierdzenia)."))

    # -------------------------------------------------------- połączenie
    def handshake(self) -> dict:
        """Czeka na start płytki i odczytuje ustawienia. Nie wykonuje żadnego ruchu."""
        boots = getattr(self.t, "boots", False)
        end = time.monotonic() + (2.5 if boots else 0.0)
        while time.monotonic() < end and not self.version:
            if s := self._line(0.1):
                self._note(s)
        for _ in range(6):
            try:
                self.status(timeout=0.6)
                break
            except LinkError:
                continue
        else:
            raise LinkError(tr("Sterownik GRBL nie odpowiada. Sprawdź port, prędkość łącza (zwykle 115200) i "
                               "zasilanie."))
        for _ in range(12):                  # WCO przychodzi tylko w niektórych raportach
            self.status(timeout=1.0)
        opt = ""
        if self.state in ("Idle", "Alarm"):
            for s in self.command("$I"):
                if m := re.match(r"\[VER:v?(\d+\.\d+\w*)", s):
                    self.version = m[1]
                elif s.startswith("[OPT:"):
                    opt = s[5:-1]
            self.read_settings()
        if m := re.match(r"(\d+)\.(\d+)", self.version):
            if (int(m[1]), int(m[2])) < (1, 1):
                raise LinkError(tr("Sterownik ma GRBL {a}. Program wymaga wersji 1.1 lub nowszej.", a=self.version))
        size = opt.split(",")[2] if opt.count(",") >= 2 else ""
        self.rx = min(1023, max(64, int(size) - 1)) if size.isdigit() else 127
        g = self.settings.get
        return {"model": f"GRBL {self.version}".strip(), "version": "", "transport": self.t.name, "grbl": True,
                "settings": dict(self.settings), "laser_mode": bool(g(32, 1)),
                "bed": (g(130), g(131)) if g(130) and g(131) and (g(20) or g(22)) else None}

    def read_settings(self) -> dict[int, float]:
        out = {}
        for s in self.command("$$"):
            if m := re.match(r"\$(\d+)=([-+.\d]+)", s):
                out[int(m[1])] = float(m[2])
        self.settings = out
        return out

    def status(self, with_z: bool = False, timeout: float = 1.5) -> dict:
        self._write(b"?")
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            s = self._line(left)
            if s and self._note(s) and s[0] == "<":
                return self.report(with_z)
        raise LinkError(tr("Sterownik nie odpowiada."))

    def report(self, with_z=False) -> dict:
        x, y, z = self.pos
        st = self.state.split(":")[0]
        out = {"raw": self.state, "moving": st in ("Run", "Jog", "Home"), "paused": st in ("Hold", "Door"),
               "running": self.streaming or st == "Run", "alarm": self.alarm or "?" if st == "Alarm" else "",
               "x": x - self.dev.grbl_x0, "y": y - self.dev.grbl_y0}
        if with_z:
            out["z"] = z
        return out

    # -------------------------------------------------------- ruch
    def _jog(self, mode: str, axes: dict[str, float], speed: float) -> None:
        w = "".join(f"{k}{v:.3f}" for k, v in axes.items())
        self.command(f"$J={mode}G21{w}F{max(1, round(speed * 60))}")

    def jog_abs(self, x: float, y: float, speed: float) -> None:
        self._jog("G90", {"X": x + self.dev.grbl_x0, "Y": y + self.dev.grbl_y0}, speed)

    def jog_rel(self, dx: float, dy: float, speed: float) -> None:
        a = {k: v for k, v in (("X", dx), ("Y", dy)) if abs(v) >= 0.0005}
        if a:
            self._jog("G91", a, speed)

    def jog_z(self, dz: float, speed: float) -> None:
        self._jog("G91", {"Z": dz}, speed)

    def home(self, abort=None) -> None:
        self.homing = True
        try:
            self.command("$H", 180.0, abort)
        except Aborted:
            self.stop()
            raise
        finally:
            self.homing = False

    def unlock(self) -> None:
        self.command("$X")

    def corner_guess(self) -> tuple[float, float] | None:
        """Po bazowaniu: gdzie leży przedni lewy róg stołu, jeśli maszyna liczy współrzędne ujemnie."""
        g, out = self.settings.get, []
        for i, (p, w) in enumerate(zip(self.pos, (g(130), g(131)))):
            off = (g(27) or 1.0) + 1.0
            near = int(g(23) or 0) >> i & 1         # bazowanie w stronę ujemną, czyli do rogu stołu
            out.append(-w if w and -w - off <= p <= (-off if near else -0.5) else 0.0)
        now = (self.dev.grbl_x0, self.dev.grbl_y0)
        return tuple(out) if any(out) and max(abs(a - b) for a, b in zip(out, now)) > 1 else None

    # -------------------------------------------------------- zadanie
    def halt(self) -> None:
        """Natychmiast, z dowolnego wątku: zatrzymuje ruch bez czekania na kolejkę."""
        try:
            self._write(RESET if self.homing else HOLD)
        except LinkError:
            pass                         # utratę połączenia zgłosi wątek sterownika

    def pause(self) -> None:
        self._write(HOLD)

    def resume(self) -> None:
        self._write(RESUME)

    def stop(self) -> None:
        """Hamuje, a potem kasuje bufor sterownika i wyłącza laser. Pozycja zostaje zachowana."""
        self.streaming = False
        self._write(HOLD)
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            try:
                self.status(timeout=0.3)
            except LinkError:
                break
            if self.state in ("Hold:0", "Idle", "Sleep") or self.state.startswith(("Alarm", "Door")):
                break
        self._write(RESET)
        end = time.monotonic() + 2.0
        self._buf = b""
        while time.monotonic() < end:
            if s := self._line(0.1):
                self._note(s)
                if s.lower().startswith("grbl"):
                    break
        self.status(timeout=2.0)

    def stream(self, lines: list[bytes], progress=None, abort=None, tick=None) -> None:
        """Wysyła zadanie tak, żeby bufor był pełny, ale nigdy się nie przepełnił. Wraca po skończonej pracy."""
        lines = [a for a in (re.sub(rb"\(.*?\)|;.*", b"", q).strip() for q in lines) if a]
        progress, tick = progress or (lambda a, b: None), tick or (lambda s: None)
        wait: deque[tuple[int, bytes]] = deque()
        i = used = done = 0
        ask, heard = 0.0, time.monotonic()
        self.streaming = True
        try:
            while True:
                if abort is not None and abort.is_set():
                    raise Aborted()
                out = b""
                while i < len(lines) and used + len(lines[i]) + 1 <= self.rx:
                    out += lines[i] + b"\n"
                    used += len(lines[i]) + 1
                    wait.append((len(lines[i]) + 1, lines[i]))
                    i += 1
                if out:
                    self._write(out)
                now = time.monotonic()
                if now >= ask:
                    self._write(b"?")
                    ask = now + POLL
                s = self._line(0.03)
                if s is None:
                    if now - heard > SILENCE:
                        raise LinkError(tr("Sterownik przestał odpowiadać w trakcie pracy."))
                    continue
                heard = now
                if s == "ok":
                    if wait:
                        used -= wait.popleft()[0]
                        done += 1
                elif s.startswith("error:"):
                    bad = wait[0][1].decode("ascii", "replace") if wait else "?"
                    raise LinkError(tr("Zadanie przerwane, {a} (linia {n}: {b}).", a=error_text(s[6:]), n=done + 1,
                                       b=bad))
                elif s.startswith("ALARM:"):
                    self._note(s)
                    raise LinkError(tr("Zadanie przerwane, {a}.", a=alarm_text(s[6:])))
                elif self._note(s) and s[0] == "<":
                    if self.state.startswith("Alarm"):
                        raise LinkError(tr("Zadanie przerwane, {a}.", a=alarm_text(self.alarm or "?")))
                    tick(self.report(self.dev.has_z))
                    progress(min(done, len(lines) - 1), len(lines))
                    if not wait and i >= len(lines) and self.state == "Idle":
                        break
                elif s.lower().startswith("grbl"):
                    raise LinkError(tr("Sterownik uruchomił się ponownie w trakcie pracy. Sprawdź zasilanie i kabel."))
            progress(len(lines), len(lines))
        except BaseException:
            try:
                self.stop()              # nic z bufora nie może się już wykonać, laser gaśnie
            except LinkError:
                pass
            raise
        finally:
            self.streaming = False

    def close(self) -> None:
        try:
            self._write(JOG_CANCEL)
        except LinkError:
            pass
        self.t.close()
