"""Most między interfejsem a sterownikiem: osobny wątek, kolejka poleceń, sygnały Qt."""
from __future__ import annotations

import queue
import threading
import time

from PySide6.QtCore import QObject, Signal

from ..core.devices import Device
from ..core.job import Aborted, LinkError
from ..gcc.port import GccLink, open_port
from ..i18n import tr
from ..ruida import protocol as p
from ..ruida.link import RuidaLink
from ..ruida.simulator import SimMachine, SimServer
from ..ruida.transport import TcpTransport, UdpTransport, UsbTransport, list_serial_ports


class Moves:
    """Ruchy głowicy dla sekwencji pomiarowych (układ maszyny, mm). Laser pozostaje wyłączony."""

    def __init__(self, machine, link, abort):
        self.m, self.link, self.abort = machine, link, abort

    def check(self) -> None:
        if self.abort.is_set():
            raise Aborted()

    def sleep(self, t: float) -> None:
        if self.abort.wait(t):
            raise Aborted()

    def pos(self) -> tuple[float, float]:
        st = self.m.last = self.link.status()
        self.m.status.emit(st)
        return st["x"], st["y"]

    def goto(self, x: float, y: float, speed: float, timeout=60.0) -> None:
        """Dojeżdża i sprawdza, czy głowica naprawdę jest na miejscu."""
        self.check()
        d = self.m.dev
        if not (-0.01 <= x <= d.width + 0.01 and -0.01 <= y <= d.height + 0.01):
            raise LinkError(tr("Ruch poza pole robocze maszyny."))
        x, y = max(0.0, x), max(0.0, y)
        self.link.send([p.set_speed(speed), p.jog_xy(round(x * 1000), round(y * 1000))])
        end = time.monotonic() + timeout
        last, still = None, time.monotonic()
        while time.monotonic() < end:
            self.sleep(0.04)
            q = self.pos()
            if not self.m.last["moving"] and max(abs(q[0] - x), abs(q[1] - y)) < 0.02:
                return
            if last is None or max(abs(q[0] - last[0]), abs(q[1] - last[1])) > 0.002:
                last, still = q, time.monotonic()
            elif not self.m.last["moving"] and time.monotonic() - still > 1.5:
                break                    # sterownik stoi, ale nie tam, gdzie trzeba
        raise LinkError(tr("Głowica nie dojechała do zadanej pozycji."))


class Machine(QObject):
    connected = Signal(dict)
    disconnected = Signal(str)
    status = Signal(dict)
    log = Signal(str)
    error = Signal(str)
    progress = Signal(str, int, int)
    done = Signal(str)
    result = Signal(str, object)

    POLL = 0.35
    MAX_FAILS = 8           # tyle nieudanych odczytów stanu z rzędu oznacza utratę połączenia

    def __init__(self):
        super().__init__()
        self._q: queue.PriorityQueue = queue.PriorityQueue()
        self._n = 0
        self._link: RuidaLink | GccLink | None = None
        self._abort = threading.Event()
        self._quit = False
        self._sim: SimServer | None = None
        self.dev: Device | None = None
        self.is_connected = False
        self.busy = False
        self.last: dict = {}
        self._thread = threading.Thread(target=self._loop, name="ruida", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------ kolejka
    def _put(self, name: str, fn, prio: int = 5) -> None:
        self._n += 1
        self._q.put((prio, self._n, name, fn))

    def _loop(self) -> None:
        fails = 0
        while not self._quit:
            try:
                _, _, name, fn = self._q.get(timeout=self.POLL)
            except queue.Empty:
                if self._link is None or self._link.oneway:
                    continue
                try:
                    self.last = self._link.status(bool(self.dev and self.dev.has_z))
                    fails = 0
                    self.status.emit(self.last)
                except LinkError as e:
                    # w czasie bazowania sterownik potrafi nie odpowiadać przez kilka sekund
                    fails += 1
                    if fails >= self.MAX_FAILS:
                        fails = 0
                        self._drop(str(e))
                continue
            self.busy = True
            try:
                fn()
                if name:
                    self.done.emit(name)
            except Aborted:
                self.log.emit(tr("Transmisja przerwana."))
            except LinkError as e:
                self.error.emit(str(e))
            except Exception as e:      # noqa: BLE001 - wątek sterownika musi przeżyć
                self.error.emit(tr("Błąd wewnętrzny ({a}): {e}", a=type(e).__name__, e=e))
            finally:
                self.busy = False

    def _need(self, oneway=False):
        if self._link is None:
            raise LinkError(tr("Brak połączenia ze sterownikiem."))
        if self._link.oneway and not oneway:
            raise LinkError(tr("Ta maszyna nie przyjmuje takich poleceń z komputera. Użyj jej panelu."))
        return self._link

    def _drop(self, why: str) -> None:
        if self._link:
            self._link.close()
        self._link = None
        if self._sim:
            self._sim.stop()
            self._sim = None
        self.is_connected = False
        self.disconnected.emit(why)

    # ------------------------------------------------------------ połączenie
    def connect_to(self, dev: Device) -> None:
        def run():
            if self._link:
                self._drop("")
            self.dev = dev
            self.last = {}
            if dev.kind == "gcc":
                self._link = GccLink(open_port(dev), self.log.emit)
                self.is_connected = True
                self.connected.emit(self._link.handshake())
                return
            magic = None if dev.magic < 0 else dev.magic
            if magic is None and dev.link == "usb":
                magic = p.MODELS.get(dev.model)     # po USB nie ma ACK, ufamy modelowi
            if dev.link == "sim":
                self._sim = SimServer(SimMachine(bed=(dev.width, dev.height), speedup=1.0))
                try:
                    self._sim.start()
                except OSError as e:
                    self._sim = None
                    raise LinkError(tr("Nie można uruchomić symulatora: {e}", e=e)) from e
                t = UdpTransport("127.0.0.1")
            elif dev.link == "udp":
                t = UdpTransport(dev.host)
            elif dev.link == "tcp":
                t = TcpTransport(dev.host)
            else:
                port = dev.port
                if not port:
                    c = [d for d, _, ruida in list_serial_ports() if ruida]
                    if len(c) != 1:
                        raise LinkError(tr("Nie wykryto jednoznacznie sterownika na USB. Wybierz "
                                        "port COM w ustawieniach urządzenia."))
                    port = c[0]
                t = UsbTransport(port)
            link = RuidaLink(t, magic, log=self.log.emit)
            try:
                info = link.handshake()
            except LinkError:
                t.close()
                if self._sim:
                    self._sim.stop()
                    self._sim = None
                raise
            self._link = link
            self.is_connected = True
            self.connected.emit(info)
        self._put("", run)

    def disconnect_from(self) -> None:
        self._abort.set()
        self._put("", lambda: self._drop(tr("Rozłączono.")), 0)

    def shutdown(self) -> None:
        self._abort.set()
        self._put("", lambda: self._drop(""), 0)
        self._quit = True
        self._thread.join(2)

    # ------------------------------------------------------------ polecenia
    def send(self, name: str, cmds, prio: int = 5) -> None:
        self._put(name, lambda: self._need().send(cmds), prio)

    def stop(self) -> None:
        """Najwyższy priorytet: przerywa też trwające wysyłanie."""
        self._abort.set()
        with self._q.mutex:              # nic, co czekało w kolejce, nie może ruszyć po STOP
            self._q.queue.clear()

        def run():
            link = self._need(True)
            if link.oneway:
                link.cancel()
                self.log.emit(tr("Wysyłanie przerwane. Pracującą maszynę zatrzymaj klawiszem Start/Stop na jej "
                                 "panelu i usuń tam niepełne zadanie klawiszem Delete."))
                return
            for i in range(3):
                try:
                    link.send(p.STOP)
                    return
                except LinkError:
                    if i == 2:
                        raise
        oneway = self._link is not None and self._link.oneway     # maszyny GCC program nie zatrzyma
        self._put("" if oneway else tr("Zatrzymano"), run, 0)

    def pause(self) -> None:
        self.send(tr("Wstrzymano"), p.PAUSE, 1)

    def resume(self) -> None:
        self.send(tr("Wznowiono"), p.RESUME, 1)

    def home(self) -> None:
        self.send(tr("Bazowanie XY"), p.HOME_XY)

    def jog(self, dx: float, dy: float, speed: float) -> None:
        """Ruch względny w układzie maszyny [mm]."""
        c = [p.set_speed(speed)]
        ix, iy = round(dx * 1000), round(dy * 1000)
        if ix and iy:
            c.append(p.jog_xy(ix, iy, True))
        elif ix or iy:
            c.append(p.jog_axis("x" if ix else "y", ix or iy, True))
        self.send("", c)

    def jog_z(self, dz: float, speed: float) -> None:
        self.send("", [p.set_speed(speed), p.jog_axis("z", round(dz * 1000), True)])

    def goto(self, x: float, y: float, speed: float) -> None:
        self.send("", [p.set_speed(speed), p.jog_xy(round(x * 1000), round(y * 1000))])

    def frame(self, pts, speed: float) -> None:
        """Objazd punktów (układ maszyny) z wyłączonym laserem."""
        ab = self._abort = threading.Event()

        def run():
            link = self._need()
            link.send(p.set_speed(speed))
            for i, (x, y) in enumerate(pts):
                self._wait_idle(link, ab)
                link.send(p.jog_xy(round(x * 1000), round(y * 1000)))
                self.progress.emit(tr("Ramka"), i + 1, len(pts))
            self._wait_idle(link, ab)
        self._put(tr("Ramka zakończona"), run)

    def script(self, fn) -> threading.Event:
        """Sekwencja ruchów z wyłączonym laserem (kamera). fn dostaje obiekt Moves; STOP ją przerywa."""
        ab = self._abort = threading.Event()

        def run():
            link = self._need()
            st = link.status()
            if st["running"] or st["paused"]:
                raise LinkError(tr("Sterownik wykonuje inne zadanie. Najpierw je zatrzymaj."))
            fn(Moves(self, link, ab))
        self._put("", run)
        return ab

    def _wait_idle(self, link, abort, timeout=60.0) -> None:
        end = time.monotonic() + timeout
        time.sleep(0.05)
        while time.monotonic() < end:
            if abort.is_set():
                raise Aborted()
            self.last = link.status()
            self.status.emit(self.last)
            if not self.last["moving"]:
                return
            time.sleep(0.05)
        raise LinkError(tr("Głowica nie zakończyła ruchu w oczekiwanym czasie."))

    def run_job(self, cmds, title="LaserPilot") -> None:
        ab = self._abort = threading.Event()     # własny znacznik: STOP dotyczy tylko tego zadania
        oneway = self._link is not None and self._link.oneway

        def run():
            link = self._need(True)
            if link.oneway:
                link.send(cmds, lambda a, b: self.progress.emit(tr("Wysyłanie"), a, b), ab, title)
                return
            st = link.status()
            if st["running"] or st["paused"]:
                raise LinkError(tr("Sterownik wykonuje inne zadanie. Najpierw je zatrzymaj."))
            link.send(cmds, lambda a, b: self.progress.emit(tr("Wysyłanie"), a, b), ab)
        self._put(tr("Zadanie wysłane. Uruchom je klawiszem Start/Stop na panelu maszyny.") if oneway
                  else tr("Zadanie wysłane i uruchomione"), run)

    def upload(self, name: str, cmds) -> None:
        ab = self._abort = threading.Event()
        self._put(tr("Plik {name} zapisany w sterowniku", name=name), lambda: self._need().upload(
            name, cmds, lambda a, b: self.progress.emit(tr("Wysyłanie"), a, b), ab))

    def files(self) -> None:
        self._put("", lambda: self.result.emit("files", self._need().list_files()))

    def run_file(self, n: int) -> None:
        self.send(tr("Uruchomiono plik nr {n}", n=n), p.file_run(n))

    def delete_file(self, n: int, name: str) -> None:
        def run():
            link = self._need()
            now = dict(link.list_files())       # numer mógł się zmienić od odczytu listy
            if now.get(n) != name:
                raise LinkError(tr("Lista plików w sterowniku się zmieniła. Odśwież ją."))
            link.send(p.file_delete(n))
            time.sleep(0.2)
            self.result.emit("files", link.list_files())
        self._put(tr("Usunięto plik {name}", name=name), run)

    def set_origin(self) -> None:
        def run():
            link = self._need()
            link.press_key("origin", True)
            time.sleep(0.1)
            link.press_key("origin", False)
        self._put(tr("Ustawiono punkt zerowy użytkownika"), run)

    def read_params(self, params) -> None:
        def run():
            link, out = self._need(), {}
            for i, q in enumerate(params):
                try:
                    out[q.addr] = link.read_mem(q.addr)
                except LinkError:
                    out[q.addr] = None
                self.progress.emit(tr("Odczyt parametrów"), i + 1, len(params))
            self.result.emit("params", out)
        self._put(tr("Odczytano parametry"), run)

    def write_params(self, changes: dict[int, int]) -> None:
        def run():
            link = self._need()
            bad = []
            for a, v in changes.items():
                link.write_mem(a, v)
                time.sleep(0.05)
                if link.read_mem(a) != v:
                    bad.append(f"0x{a:04X}")
            if bad:
                raise LinkError(tr("Sterownik nie przyjął parametrów: ") + ", ".join(bad))
        self._put(tr("Zapisano parametry"), run)

    def raw(self, data: bytes) -> None:
        def run():
            link = self._need()
            if data[:2] == b"\xDA\x00" and len(data) == 4:
                v = link.read_mem(data[2] << 8 | data[3])
                self.log.emit(f"<- {data[2]:02X} {data[3]:02X} = {v} (0x{v:08X})")
            else:
                link.send(data)
                self.log.emit("<- ACK" if link.t.has_ack else tr("(USB: bez potwierdzenia)"))
        self._put("", run)
