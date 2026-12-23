"""Synchroniczna rozmowa ze sterownikiem: pakiety, ACK, zapytania, pliki."""
from __future__ import annotations

import socket
import time

from ..i18n import tr
from ..core.job import Aborted
from . import protocol as p
from .transport import LinkError


class RuidaLink:
    oneway = False                       # sterownik odpowiada: znamy pozycję i stan
    streams = False                      # całe zadanie trafia do pamięci sterownika

    def __init__(self, transport, magic: int | None = None, timeout: float = 6.0, log=None):
        self.t = transport
        self.auto = magic is None
        self.sw = p.Swizzler(magic if magic is not None else p.MAGIC_DEFAULT)
        self.timeout = timeout
        self.log = log or (lambda s: None)
        self._rx = bytearray()

    # -------------------------------------------------------- pakiety
    def _pack(self, payload: bytes) -> bytes:
        enc = self.sw.encode(payload)
        return p.udp_packet(enc) if self.t.checksum else enc

    def _wait_ack(self, timeout: float) -> int | None:
        """Zwraca surowy bajt odpowiedzi; reszta danych zostaje w buforze."""
        end = time.monotonic() + timeout
        while not self._rx:
            left = end - time.monotonic()
            if left <= 0:
                return None
            self._rx += self.t.read(left)
        raw = self._rx[0]
        del self._rx[0]
        return raw

    def _send_packet(self, payload: bytes, timeout: float | None = None) -> None:
        """Wysyła jeden pakiet i czeka na ACK.

        Po NAK/ERR pakiet jest powtarzany (sterownik go odrzucił). Po przekroczeniu
        czasu NIE jest powtarzany: protokół nie numeruje pakietów, więc powtórka
        mogłaby zdublować ruch głowicy albo uszkodzić zadanie.
        """
        self._rx.clear()
        pkt = self._pack(payload)
        for _ in range(4):
            self.t.write(pkt)
            if not self.t.has_ack:
                return
            raw = self._wait_ack(timeout or self.timeout)
            if raw is None:
                raise LinkError(tr("Sterownik nie odpowiada (brak potwierdzenia)."))
            code = self.sw.decode(bytes((raw,)))[0]
            if code in (p.ACK, p.ENQ):
                return
            if code in (p.NAK, p.ERR):       # zrzuty z RDC644x pokazują ERR (0x46) przy złej sumie
                self.log(tr("Pakiet odrzucony - powtarzam"))
                continue
            raise LinkError(tr("Nieoczekiwana odpowiedź 0x{raw:02X} - zły wariant szyfrowania?", raw=raw))
        raise LinkError(tr("Sterownik wielokrotnie odrzucił pakiet (błędna suma kontrolna)."))

    def send(self, cmds, progress=None, abort=None) -> None:
        if isinstance(cmds, (bytes, bytearray)):
            cmds = [bytes(cmds)]
        packets = list(p.chunks(cmds))
        for i, pk in enumerate(packets):
            if abort is not None and abort.is_set():
                raise Aborted()
            self._send_packet(pk)
            if progress:
                progress(i + 1, len(packets))

    # -------------------------------------------------------- zapytania
    def query(self, cmd: bytes, prefix: bytes, timeout: float = 1.5, min_len: int = 0) -> bytes:
        """Wysyła zapytanie i zwraca odszyfrowaną odpowiedź zaczynającą się od prefix."""
        self.t.drain()
        self._send_packet(cmd, timeout=timeout)
        buf = bytearray(self.sw.decode(bytes(self._rx)))
        self._rx.clear()
        end = time.monotonic() + timeout
        while True:
            for c in p.split_commands(bytes(buf)):
                if c.startswith(prefix) and len(c) >= min_len:
                    if min_len or c.endswith(b"\x00"):
                        return c
            left = end - time.monotonic()
            if left <= 0:
                for c in p.split_commands(bytes(buf)):
                    if c.startswith(prefix) and not min_len:
                        return c
                raise LinkError(tr("Brak odpowiedzi na zapytanie."))
            buf += self.sw.decode(self.t.read(min(left, 0.25)))

    def read_mem(self, addr: int, signed: bool = False, timeout: float = 1.5) -> int:
        cmd = p.get_mem(addr)
        r = self.query(cmd, b"\xDA\x01" + cmd[2:4], timeout, min_len=9)
        return (p.dec35 if signed else p.dec35u)(r[4:9])

    def read_text(self, addr: int) -> str:
        cmd = p.get_mem(addr)
        r = self.query(cmd, b"\xDA\x01" + cmd[2:4], 0.8)
        return r[4:].split(b"\x00")[0].decode("ascii", "replace").strip()

    def write_mem(self, addr: int, value: int) -> None:
        self.send(p.set_mem(addr, value))

    # -------------------------------------------------------- połączenie
    def handshake(self) -> dict:
        """Wykrywa magic, odczytuje model i wymiary. Nie wykonuje żadnego ruchu."""
        probe = p.get_mem(p.MEM_CARD_ID)
        if self.t.has_ack:
            self.t.drain()
            self._rx.clear()
            raw = None
            for _ in range(3):
                self.t.write(self._pack(probe))
                raw = self._wait_ack(1.0)
                if raw is not None:
                    break
            if raw is None:
                raise LinkError(tr("Sterownik nie odpowiada. Sprawdź adres IP, kabel i zasilanie."))
            if self.sw.decode(bytes((raw,)))[0] not in (p.ACK, p.ENQ, p.NAK, p.ERR):
                magic = p.magic_from_ack(raw)
                if not self.auto:
                    self.log(tr("Wybrany wariant nie pasuje - wykryto magic 0x{magic:02X}", magic=magic))
                self.sw.set_magic(magic)
            time.sleep(0.05)
            card = self._try_mem(p.MEM_CARD_ID)
        else:
            order = [self.sw.magic] if not self.auto else \
                list(dict.fromkeys([self.sw.magic, *p.KNOWN_MAGIC]))
            card = None
            for m in order:
                self.sw.set_magic(m)
                card = self._try_mem(p.MEM_CARD_ID, 1.0)
                if card is not None:
                    break
            if card is None:
                raise LinkError(tr("Sterownik nie odpowiada na USB. Sprawdź port COM i model."))
        info = {"magic": self.sw.magic, "card_id": card,
                "model": p.CARD_IDS.get(card, f"karta 0x{card:08X}" if card else tr("nieznany")),
                "transport": self.t.name}
        bx, by = self._try_mem(p.MEM_BED_X), self._try_mem(p.MEM_BED_Y)
        info["bed"] = (bx / 1000, by / 1000) if bx and by else None
        try:
            info["version"] = self.read_text(p.MEM_VERSION)
        except LinkError:
            info["version"] = ""
        return info

    def _try_mem(self, addr: int, timeout: float = 1.5) -> int | None:
        try:
            return self.read_mem(addr, timeout=timeout)
        except LinkError:
            return None

    def status(self, with_z: bool = False) -> dict:
        st = self.read_mem(p.MEM_STATUS)
        out = {"raw": st, "moving": bool(st & p.ST_MOVING), "paused": bool(st & p.ST_PAUSED),
               "running": bool(st & p.ST_RUNNING),
               "x": self.read_mem(p.MEM_POS_X, True) / 1000,
               "y": self.read_mem(p.MEM_POS_Y, True) / 1000}
        if with_z:
            out["z"] = self.read_mem(p.MEM_POS_Z, True) / 1000
        return out

    # -------------------------------------------------------- ruch i sterowanie (układ maszyny, mm)
    def jog_abs(self, x: float, y: float, speed: float) -> None:
        self.send([p.set_speed(speed), p.jog_xy(round(x * 1000), round(y * 1000))])

    def jog_rel(self, dx: float, dy: float, speed: float) -> None:
        c = [p.set_speed(speed)]
        ix, iy = round(dx * 1000), round(dy * 1000)
        if ix and iy:
            c.append(p.jog_xy(ix, iy, True))
        elif ix or iy:
            c.append(p.jog_axis("x" if ix else "y", ix or iy, True))
        self.send(c)

    def jog_z(self, dz: float, speed: float) -> None:
        self.send([p.set_speed(speed), p.jog_axis("z", round(dz * 1000), True)])

    def home(self, abort=None) -> None:
        self.send(p.HOME_XY)

    def halt(self) -> None:
        """Ruida: STOP idzie zwykłą kolejką z najwyższym priorytetem."""

    def stop(self) -> None:
        for i in range(3):
            try:
                self.send(p.STOP)
                return
            except LinkError:
                if i == 2:
                    raise

    def pause(self) -> None:
        self.send(p.PAUSE)

    def resume(self) -> None:
        self.send(p.RESUME)

    # -------------------------------------------------------- pliki
    def list_files(self) -> list[tuple[int, str]]:
        n = self.read_mem(p.MEM_DOC_COUNT)
        out = []
        for i in range(1, min(n, 999) + 1):
            cmd = p.file_name_query(i)
            try:
                r = self.query(cmd, cmd[:4], 1.5)
                name = r[4:].split(b"\x00")[0].decode("ascii", "replace")
            except LinkError:
                name = "?"
            out.append((i, name))
        return out

    def upload(self, name: str, cmds: list[bytes], progress=None, abort=None) -> None:
        self.send(p.file_begin(name) + list(cmds), progress, abort)

    def press_key(self, name: str, down: bool) -> None:
        """Klawisz panelu - tylko przez sieć (port 50207)."""
        host = getattr(self.t, "addr", None)
        if host is None:
            raise LinkError(tr("Klawisze panelu są dostępne tylko przez UDP."))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.bind(("", p.PORT_KEYS_LOCAL))
            except OSError as e:
                raise LinkError(tr("Port {a} zajęty: {e}", a=p.PORT_KEYS_LOCAL, e=e)) from e
            s.settimeout(0.3)
            pkt = p.key_event(name, down)
            for _ in range(3 if not down else 1):   # puszczenie klawisza jest krytyczne
                s.sendto(pkt, (host[0], p.PORT_KEYS))
                try:
                    s.recvfrom(64)
                    return
                except OSError:
                    continue

    def close(self) -> None:
        self.t.close()
