"""Symulator sterownika Ruida: UDP/TCP 50200, klawisze 50207, pamięć, pliki, zadania.

Służy do testów i do pracy "na sucho" bez maszyny.
"""
from __future__ import annotations

import math
import socket
import threading
import time

from . import protocol as p


class SimMachine:
    """Stan i logika sterownika, niezależne od transportu."""

    def __init__(self, magic: int = 0x88, bed=(900.0, 600.0), speedup: float = 1.0):
        self.sw = p.Swizzler(magic)
        self.mem = {p.MEM_CARD_ID: 0x65106510, p.MEM_BED_X: int(bed[0] * 1000),
                    p.MEM_BED_Y: int(bed[1] * 1000), 0x0023: 1_000_000, 0x0033: 600_000,
                    0x0025: 10_000_000, 0x0035: 3_000_000, 0x0005: 500_000,
                    0x0021: 6_000, 0x0031: 6_000, 0x0046: 200_000}
        self.pos = {"x": 0, "y": 0, "z": 0, "u": 0}
        self.origin = (0, 0)
        self.speed = 100.0
        self.files: list[tuple[str, bytes]] = []
        self.received = bytearray()       # ostatnie zadanie (odszyfrowane)
        self.log: list[bytes] = []
        self.paused = self.running = self.moving = False
        self.speedup = speedup
        self._saving: str | None = None
        self._in_job = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.jobs_done = 0
        self.trace: list[tuple[int, int, int, int]] = []     # odcinki wypalone wiązką [µm]
        self.beams: list[tuple[int, int]] = []               # dla każdego z nich: wysokość Z i włączone lasery

    # ------------------------------------------------ wejście
    def packet(self, raw: bytes, checksum: bool) -> list[bytes]:
        """Zwraca listę zaszyfrowanych odpowiedzi."""
        if checksum:
            if len(raw) < 3:
                return []
            body = raw[2:]
            if (raw[0] << 8 | raw[1]) != (sum(body) & 0xFFFF):
                return [self.sw.encode(bytes((p.ERR,)))]
        else:
            body = raw
        out = [self.sw.encode(bytes((p.ACK,)))]
        for c in p.split_commands(self.sw.decode(body)):
            r = self.command(c)
            if r:
                out.append(self.sw.encode(r))
        return out

    def command(self, c: bytes) -> bytes | None:
        self.log.append(c)
        del self.log[:-20000]
        k = c[:2]
        if c[0] == 0xDA and len(c) >= 4 and not (self._in_job and c[1] == 1):
            addr = c[2] << 8 | c[3]
            if c[1] == 0:
                if addr == p.MEM_VERSION:
                    return b"\xDA\x01" + c[2:4] + b"SYMULATOR-1.0\x00"
                return b"\xDA\x01" + c[2:4] + p.enc35(self.read(addr))
            if c[1] == 1 and len(c) >= 9:
                self.mem[addr] = p.dec35u(c[4:9])
            return None
        if k == b"\xE8\x02":
            self._saving = ""
            return None
        if k == b"\xE7\x01":
            self._saving = c[2:].split(b"\x00")[0].decode("ascii", "replace")
            self._in_job = True
            self.received.clear()
            return None
        if k == b"\xE8\x01":
            n = p.dec14u(c[2:4])
            name = self.files[n - 1][0] if 1 <= n <= len(self.files) else ""
            return c[:4] + name.encode("ascii") + b"\x00"
        if k == b"\xE8\x00":
            n = p.dec14u(c[2:4])
            if n == 0:
                self.files.clear()
            elif n <= len(self.files):
                del self.files[n - 1]
            return None
        if k == b"\xE8\x03":
            n = p.dec14u(c[2:4])
            if 1 <= n <= len(self.files):
                self.run(self.files[n - 1][1])
            return None
        if not self._in_job:
            if k in (p.REF_MACHINE, p.REF_ORIGIN, p.REF_CURRENT):
                self._in_job = True
                self.received.clear()
            else:
                self.realtime(c)
                return None
        if k in (p.STOP, p.PAUSE, p.RESUME):
            self.realtime(c)
            return None
        self.received += c
        if c[:1] == p.EOF:
            self._in_job = False
            data = bytes(self.received)
            if self._saving is not None:
                self.files.append((self._saving or "BEZNAZWY", data))
                self._saving = None
            else:
                self.run(data)
        return None

    def read(self, addr: int) -> int:
        if addr == p.MEM_STATUS:
            return (p.ST_MOVING if self.moving else 0) | (p.ST_PAUSED if self.paused else 0) | \
                   (p.ST_RUNNING if self.running else 0) | 0x16_0000
        for a, axis in ((p.MEM_POS_X, "x"), (p.MEM_POS_Y, "y"), (p.MEM_POS_Z, "z"),
                        (p.MEM_POS_U, "u")):
            if addr == a:
                return int(self.pos[axis])
        if addr == p.MEM_DOC_COUNT:
            return len(self.files)
        return self.mem.get(addr, 0)

    # ------------------------------------------------ ruch
    def realtime(self, c: bytes) -> None:
        k = c[:2]
        if k == p.STOP:
            self.halt()
        elif k == p.PAUSE:
            self.paused = self.running
        elif k == p.RESUME:
            self.paused = False
        elif k == p.HOME_XY:
            self.goto(0, 0, 200)
        elif k == p.HOME_Z:
            self.pos["z"] = 0
        elif k == b"\xC9\x02" and len(c) >= 7:
            self.speed = p.dec35(c[2:7]) / 1000
        elif c[0] == 0xD9 and len(c) >= 8:
            rel = c[2] == p.JOG_CURRENT
            if c[1] == 0x10:
                x, y = p.dec35(c[3:8]), p.dec35(c[8:13])
                if rel:
                    x, y = self.pos["x"] + x, self.pos["y"] + y
                self.goto(x, y, self.speed)
            else:
                axis = "xyzu"[c[1] & 3]
                v = p.dec35(c[3:8]) + (self.pos[axis] if rel else 0)
                if axis in "xy":
                    t = dict(self.pos, **{axis: v})
                    self.goto(t["x"], t["y"], self.speed)
                else:
                    self.pos[axis] = v

    def key(self, c: bytes) -> None:
        if len(c) >= 3 and c[0] == 0xA5 and c[1] == 0x50 and c[2] == p.KEY["origin"]:
            self.origin = (self.pos["x"], self.pos["y"])

    def halt(self) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(2)
        self.running = self.paused = self.moving = False

    def _clamp(self, x, y):
        return (min(max(x, 0), self.mem[p.MEM_BED_X]), min(max(y, 0), self.mem[p.MEM_BED_Y]))

    def goto(self, x, y, speed) -> None:
        self.halt()
        self._stop.clear()
        self.moving = True
        x, y = self._clamp(x, y)
        self._thread = threading.Thread(target=self._move_thread, args=(x, y, speed), daemon=True)
        self._thread.start()

    def _move_thread(self, x, y, speed) -> None:
        self._travel(x, y, speed)
        self.moving = False

    def _travel(self, x, y, speed) -> bool:
        x0, y0 = self.pos["x"], self.pos["y"]
        dur = math.hypot(x - x0, y - y0) / 1000 / max(speed, 0.1) / self.speedup
        t0 = time.monotonic()
        paused = 0.0
        while True:
            if self._stop.is_set():
                return False
            if self.paused:
                time.sleep(0.02)
                paused += 0.02
                continue
            f = 1.0 if dur <= 0 else min(1.0, (time.monotonic() - t0 - paused) / dur)
            self.pos["x"] = round(x0 + (x - x0) * f)
            self.pos["y"] = round(y0 + (y - y0) * f)
            if f >= 1.0:
                return True
            time.sleep(min(0.01, dur))

    def _lift(self, dz: int, speed: float) -> bool:
        z0, t, dur = self.pos["z"], 0.0, abs(dz) / 1000 / speed / self.speedup
        while t < dur:
            if self._stop.is_set():
                return False
            time.sleep(min(0.01, dur - t))
            if not self.paused:
                t += min(0.01, dur - t)
                self.pos["z"] = round(z0 + dz * min(1.0, t / dur))
        self.pos["z"] = z0 + dz
        return True

    def run(self, data: bytes) -> None:
        self.halt()
        self._stop.clear()
        self.running = self.moving = True
        self._thread = threading.Thread(target=self._job_thread, args=(data,), daemon=True)
        self._thread.start()

    def _job_thread(self, data: bytes) -> None:
        ox = oy = 0
        x = y = 0
        speed = 100.0
        debt = 0.0
        ok = True
        mask, vz = 1, 10.0
        for c in p.split_commands(data):
            k = c[:2]
            if k == p.REF_CURRENT:
                ox, oy = self.pos["x"], self.pos["y"]
            elif k == p.REF_ORIGIN:
                ox, oy = self.origin
            elif k == b"\xC9\x02":
                speed = p.dec35(c[2:7]) / 1000
            elif k == b"\xC9\x03":
                vz = max(0.1, p.dec35(c[2:7]) / 1000)
            elif k == b"\xCA\x03":
                mask = c[2]
            elif k == b"\x80\x03" and len(c) == 7:
                ok = self._travel(ox + x, oy + y, 500.0) and self._lift(p.dec35(c[2:7]), vz)
                debt = 0.0
                if not ok:
                    break
            elif c[0] in _MOTION:
                nx, ny, cut = apply_motion(c, x, y)
                if cut and len(self.trace) < 100_000:
                    self.trace.append((ox + x, oy + y, ox + nx, oy + ny))
                    self.beams.append((self.pos["z"], mask))
                v = speed if cut else 500.0
                debt += math.hypot(nx - x, ny - y) / 1000 / v / self.speedup
                x, y = nx, ny
                if debt > 0.02:            # krótkie odcinki wykonujemy zbiorczo
                    ok = self._travel(ox + x, oy + y, _dist(self.pos, ox + x, oy + y) / 1000
                                      / debt / self.speedup)
                    debt = 0.0
                    if not ok:
                        break
                else:
                    self.pos["x"], self.pos["y"] = ox + x, oy + y
            if self._stop.is_set():
                ok = False
                break
        if ok:
            self.jobs_done += 1
        self.running = self.moving = self.paused = False


_MOTION = {0x88, 0x89, 0x8A, 0x8B, 0xA8, 0xA9, 0xAA, 0xAB}


def _dist(pos, x, y) -> float:
    return max(1.0, math.hypot(pos["x"] - x, pos["y"] - y))


def apply_motion(c: bytes, x: int, y: int) -> tuple[int, int, bool]:
    cut = bool(c[0] & 0x20)
    op = c[0] & 0x03
    if op == 0:
        return p.dec35(c[1:6]), p.dec35(c[6:11]), cut
    if op == 1:
        return x + p.dec14(c[1:3]), y + p.dec14(c[3:5]), cut
    if op == 2:
        return x + p.dec14(c[1:3]), y, cut
    return x, y + p.dec14(c[1:3]), cut


class SimServer:
    """Udostępnia SimMachine przez UDP (domyślnie) i TCP."""

    def __init__(self, machine: SimMachine | None = None, host: str = "127.0.0.1"):
        self.m = machine or SimMachine()
        self.host = host
        self._run = False
        self._socks: list[socket.socket] = []

    def start(self, tcp: bool = True) -> None:
        self._run = True
        for port, fn in ((p.PORT_CMD, self._udp_cmd), (p.PORT_KEYS, self._udp_key)):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind((self.host, port))
            s.settimeout(0.2)
            self._socks.append(s)
            threading.Thread(target=fn, args=(s,), daemon=True).start()
        if tcp:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind((self.host, p.PORT_CMD))
            s.listen(1)
            s.settimeout(0.2)
            self._socks.append(s)
            threading.Thread(target=self._tcp, args=(s,), daemon=True).start()

    def stop(self) -> None:
        self._run = False
        self.m.halt()
        for s in self._socks:
            s.close()
        self._socks.clear()

    def _udp_cmd(self, s) -> None:
        while self._run:
            try:
                raw, src = s.recvfrom(4096)
                for r in self.m.packet(raw, True):
                    s.sendto(r, src)
            except (TimeoutError, ConnectionResetError):
                continue
            except OSError:
                return

    def _udp_key(self, s) -> None:
        while self._run:
            try:
                raw, src = s.recvfrom(256)
                self.m.key(raw)
                s.sendto(b"\xCC", src)
            except (TimeoutError, ConnectionResetError):
                continue
            except OSError:
                return

    def _tcp(self, s) -> None:
        while self._run:
            try:
                conn, _ = s.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(0.2)
                while self._run:
                    try:
                        raw = conn.recv(4096)
                    except TimeoutError:
                        continue
                    except OSError:
                        break
                    if not raw:
                        break
                    try:
                        conn.sendall(b"".join(self.m.packet(raw, False)))
                    except OSError:
                        break
