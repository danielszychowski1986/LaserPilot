"""Rozmowa z płytką Lihuiyu: paczki z sumą kontrolną, potwierdzenia, pauza, STOP i ruch ręczny.

Płytka nie podaje położenia głowicy, więc program liczy je sam od bazowania. Z USB rozmawia tylko wątek
sterownika; pauza i STOP z okna ustawiają znacznik, który ten wątek sprawdza co kilka milisekund.
"""
from __future__ import annotations

import time

from ..core.devices import Device
from ..core.job import Aborted, LinkError
from ..i18n import tr
from .codes import Decoder, crc, distance
from .egv import grid, packets

OK, ERROR, FINISH, BUSY, POWER, SERIAL = 206, 207, 236, 238, 239, 204
KNOWN = (OK, ERROR, FINISH, BUSY, POWER, SERIAL)
RAPID = 100.0                            # ostrożna prędkość szybkich ruchów, tylko do odliczania czasu [mm/s]
SILENCE = 3.0                            # tyle błędów USB z rzędu oznacza utratę połączenia [s]
NOT_HOMED = "home"                       # „alarm”: położenie głowicy jest nieznane
NEED_HOME = tr("Program nie zna położenia głowicy. Zbazuj ją najpierw (przycisk z domkiem w panelu Ruch).")


def alarm_text(code: str) -> str:
    return tr("program nie zna położenia głowicy")


class LihuiyuLink:
    oneway = False
    streams = True                       # zadanie płynie przez cały czas pracy, komputer musi zostać włączony

    def __init__(self, transport, dev: Device, log=None):
        self.t, self.dev, self.log = transport, dev, log or (lambda s: None)
        self.x = self.y = 0                              # od zera maszyny [mil]
        self.known = False
        self.until = 0.0                                 # do kiedy trwa ostatni ruch ręczny
        self.streaming = self.paused = False
        self._halt = self._toggle = False
        self.pace = 0.002                                # odstęp pytań o stan [s]
        self.slack = 1.0                                 # testy skracają nim czekanie na koniec ruchu

    # -------------------------------------------------------- paczki
    def _state(self) -> int:
        """Stan płytki. Pojedyncze błędy USB są normalne (zakłócenia od zasilacza rury)."""
        end = 0.0
        while True:
            try:
                s = self.t.status()
                if s:
                    return s
                why = tr("brak odpowiedzi")
            except LinkError as e:
                why = str(e)
            now = time.monotonic()
            end = end or now + SILENCE
            if now > end:
                raise LinkError(tr("Utracono połączenie z płytką ({e}). Wyłącz laser wyłącznikiem na maszynie, bo "
                                   "głowica mogła stanąć z włączoną wiązką.", e=why))
            time.sleep(0.02)

    def _packet(self, body: bytes) -> bytes:
        return b"\0" + body + bytes([crc(body)])

    def _send(self, body: bytes, watch=None) -> None:
        """Wysyła paczkę i czeka na potwierdzenie. watch() jest wołane podczas czekania."""
        watch = watch or (lambda: None)
        low = 0.0
        while (s := self._state()) in (BUSY, POWER):     # bufor płytki jest pełny albo nie ma zasilania
            watch()
            low = low or time.monotonic() if s == POWER else 0.0
            if low and time.monotonic() - low > SILENCE:
                raise LinkError(tr("Płytka nie ma zasilania. Włącz laser."))
            time.sleep(self.pace)
        while True:
            clean, done, n = True, 0, 0
            try:
                self.t.send(self._packet(body))
            except LinkError:
                clean = False
            while True:
                watch()
                try:
                    s = self.t.status()
                except LinkError:
                    s = 0
                if s == 0:
                    clean = False
                    self._state()                        # po dłuższej ciszy zgłosi utratę połączenia
                    continue
                if s == ERROR and clean:
                    break                                # zła suma kontrolna: jeszcze raz
                if s in (OK, ERROR, SERIAL):
                    return                               # po błędzie USB 207 dotyczy tego błędu, nie paczki
                if s == FINISH:
                    done += 1
                    if done >= 5:                        # krótki odcinek skończył się, zanim zdążyliśmy spytać
                        return
                n += 1
                if n > 3 or s == FINISH:                 # zwykle płytka potwierdza od razu, a każda przerwa spowalnia
                    time.sleep(self.pace)

    def _realtime(self, body: bytes, again: bool) -> None:
        """Polecenie wykonywane od razu, poza kolejką. again: można je bezpiecznie powtórzyć."""
        body, end = body.ljust(30, b"F"), time.monotonic() + 2.0
        while True:
            sent = True
            try:
                self.t.send(self._packet(body))
            except LinkError:
                sent = False
            soon = time.monotonic() + 0.1
            while time.monotonic() < soon:
                s = self._state()
                if s in (OK, FINISH, SERIAL) or s == BUSY and not again:
                    return
                if s == ERROR and sent:
                    break
                time.sleep(self.pace)
            if time.monotonic() > end:
                raise LinkError(tr("Płytka nie potwierdziła polecenia. Zatrzymaj laser wyłącznikiem na maszynie."))

    # -------------------------------------------------------- połączenie
    def handshake(self) -> dict:
        """Sprawdza, czy płytka odpowiada. Nie wykonuje żadnego ruchu."""
        s, end = 0, time.monotonic() + 2.0
        while time.monotonic() < end:
            try:
                s = self.t.status()
            except LinkError:
                s = 0
            if s in KNOWN and s != POWER:
                break
            time.sleep(0.05)
        else:
            raise LinkError(tr("Płytka nie ma zasilania. Włącz laser.") if s == POWER else
                            tr("Płytka nie odpowiada. Sprawdź, czy laser jest włączony i czy to płytka Lihuiyu."))
        return {"model": f"{self.dev.board} Nano" if self.dev.board in ("M2", "M3") else f"LASER-{self.dev.board}",
                "version": "", "transport": self.t.name, "m2": True}

    def status(self, with_z: bool = False) -> dict:
        self._state()
        return self.report()

    def report(self) -> dict:
        k = grid(self.dev)
        out = {"raw": "", "moving": self.streaming and not self.paused or time.monotonic() < self.until,
               "paused": self.paused, "running": self.streaming, "alarm": "" if self.known else NOT_HOMED}
        return {**out, "x": self.x / k[0], "y": self.y / k[1]} if self.known else out

    # -------------------------------------------------------- ruch
    def _settle(self, abort=None) -> None:
        """Nowe polecenie przerwałoby poprzedni ruch, dlatego trzeba go odczekać."""
        while (left := self.until - time.monotonic()) > 0:
            if self._halt or abort is not None and abort.is_set():
                raise Aborted()
            time.sleep(min(left, 0.02))

    def _move(self, x: int, y: int, abort=None) -> None:
        dx, dy = int(x) - self.x, int(y) - self.y
        if not dx and not dy:
            return
        self._settle(abort)
        b = b"I"
        if dx:
            b += (b"T" if dx < 0 else b"B") + distance(abs(dx))
        if dy:
            b += (b"L" if dy < 0 else b"R") + distance(abs(dy))
        b += b"S1P"
        n = -(-len(b) // 30) * 30
        for i in range(0, n, 30):
            self._send(b.ljust(n, b"F")[i:i + 30])
        self.x, self.y = self.x + dx, self.y + dy
        self.until = time.monotonic() + (max(abs(dx), abs(dy)) * 0.0254 / RAPID + 0.25) * self.slack

    def _mils(self, x: float, y: float) -> tuple[int, int]:
        k = grid(self.dev)
        return round(x * k[0]), round(y * k[1])

    def jog_abs(self, x: float, y: float, speed: float = 0) -> None:
        if not self.known:
            raise LinkError(NEED_HOME)
        self._move(*self._mils(x, y))

    def jog_rel(self, dx: float, dy: float, speed: float = 0) -> None:
        a, b = self._mils(dx, dy)
        x, y = self.x + a, self.y + b
        if self.known:                                   # po drugiej stronie stołu nie ma krańcówek
            w, h = self._mils(self.dev.width, self.dev.height)
            x, y = min(w, max(0, x)), min(h, max(0, y))
        self._move(x, y)

    def jog_z(self, dz: float, speed: float) -> None:
        raise LinkError(tr("Ta płytka nie steruje osią Z."))

    def home(self, abort=None) -> None:
        self._halt = False
        self._settle(abort)
        far = max(self.x, self.y) if self.known else max(self._mils(self.dev.width, self.dev.height))
        self.known = False
        self._send(b"IPP".ljust(30, b"F"))
        self.until = time.monotonic() + (far * 0.0254 / 60 + 2.0) * self.slack
        try:
            self._settle(abort)
        except Aborted:
            self.stop()
            raise
        self.x = self.y = 0
        self.known = True

    def unlock(self) -> None:
        """Puszcza silniki, żeby głowicę dało się przesunąć ręką."""
        self._settle()
        self._send(b"IS2P".ljust(30, b"F"))
        self.known = False

    def corner_guess(self) -> None:
        return None

    # -------------------------------------------------------- zadanie
    def halt(self) -> None:
        """Z dowolnego wątku. Wątek sterownika wyśle STOP przy najbliższym sprawdzeniu, czyli w kilka milisekund."""
        self._halt = True

    def pause(self) -> None:
        if self.streaming and not self.paused:
            self._toggle = self.paused = True

    def resume(self) -> None:
        if self.streaming and self.paused:
            self._toggle, self.paused = True, False

    def stop(self) -> None:
        """Kasuje bufor płytki i gasi laser. Jeśli głowica była w ruchu, jej położenie przestaje być znane."""
        moving = self.streaming or time.monotonic() < self.until
        self.streaming = self.paused = self._toggle = False
        self.until = 0.0
        if moving:
            self.known = False
        self._realtime(b"I", again=True)
        self._halt = False
        if moving:
            self.log(tr("Zatrzymano w trakcie ruchu. Przed następnym zadaniem zbazuj głowicę."))

    def stream(self, job, progress=None, abort=None, tick=None) -> None:
        """Wysyła zadanie odcinek po odcinku. Wraca, gdy płytka skończy pracę."""
        progress, tick = progress or (lambda a, b: None), tick or (lambda s: None)
        rel = getattr(job, "home", None)
        if rel is None and not self.known:
            raise LinkError(NEED_HOME)
        here = (self.x, self.y)
        goal = job.start if rel is None else (job.start[0] - rel[0] + self.x, job.start[1] - rel[1] + self.y)
        todo, first = [], True
        for s in job:
            if first and not s.startswith(b"AT"):        # dojazd do początku zadania
                i, first = s.index(b"N"), False
                dx, dy = goal[0] - self.x, goal[1] - self.y
                s = s[:i] + (b"" if not dx else (b"T" if dx < 0 else b"B") + distance(abs(dx))) + \
                    (b"" if not dy else (b"L" if dy < 0 else b"R") + distance(abs(dy))) + s[i:]
            todo.append((s.startswith(b"AT"), packets(s)))
        total, n = max(1, sum(len(p) for _, p in todo)), 0
        track = Decoder(self.dev.board)
        track.x, track.y = self.x, self.y
        self._settle(abort)
        self._halt = self._toggle = self.paused = False
        self.streaming, shown = True, 0.0

        def watch() -> None:
            nonlocal shown
            if self._halt or abort is not None and abort.is_set():
                raise Aborted()
            if self._toggle:
                self._toggle = False
                self._realtime(b"PN", again=False)
            now = time.monotonic()
            if now - shown > 0.15:
                shown = now
                self.x, self.y = track.x, track.y
                tick(self.report())
                progress(min(n, total - 1), total)

        def rest() -> None:
            while self.paused or self._toggle:
                watch()
                self._state()
                time.sleep(0.02)
        try:
            for plain, parts in todo:
                for p in parts:
                    rest()
                    watch()
                    self._send(p, watch)
                    if not plain:
                        track.packet(p)
                    n += 1
                while not plain:                         # koniec odcinka: płytka sama zgłasza, że skończyła
                    watch()
                    if not self._state() & 0x02 and not self.paused:
                        break
                    time.sleep(self.pace)
            self.x, self.y = track.x, track.y
            self.streaming = False
            if rel is not None:
                self._move(*here)                        # głowica wraca tam, skąd zaczęła
            progress(total, total)
        except BaseException:
            try:
                self.stop()                              # nic z bufora nie może się już wykonać, laser gaśnie
            except LinkError as e:
                self.log(str(e))
            raise
        finally:
            self.streaming = self.paused = False

    def close(self) -> None:
        self.t.close()
