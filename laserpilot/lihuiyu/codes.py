"""Elementy języka LHYMICRO-GL: odległości, kody prędkości, suma kontrolna i odczyt strumienia.

Napisane na podstawie opisu protokołu i programu MeerK40t (licencja MIT, zob. LICENCJE-BIBLIOTEK.txt):
https://github.com/meerk40t/meerk40t/wiki/Tech:-Lhymicro-Control-Protocols
Wszystkie odległości są w milach (1/1000 cala), czyli w krokach silnika.
"""
from __future__ import annotations

import math

MIL = 0.0254                             # jeden krok silnika [mm]
PACKET = 30                              # tyle znaków mieści się w jednej paczce

# nazwa z płytki (6C6879-LASER-xx) -> opis w ustawieniach urządzenia
BOARDS = {"M2": "M2 Nano (LASER-M2), HT Master5, HT Master6, HT-XEON", "M3": "M3 Nano (LASER-M3)", "M1": "LASER-M1",
          "M": "LASER-M", "B2": "LASER-B2", "B1": "LASER-B1", "B": "LASER-B", "A": "LASER-A"}
_OLD = ("A", "B", "B1")                  # inny zegar i brak trybu wolnego
_NO_DIAGONAL = ("A", "B", "M")           # te płytki nie znają korekty prędkości na skos
DIAGONAL = 0.261199033289                # o ile zwolnić, gdy pracują oba silniki naraz

VECTOR_MAX, RASTER_MAX = 240.0, 500.0    # [mm/s]
RUN = {1: 128, 2: 256, 3: 384, 4: 448}   # droga hamowania poza wzorem przy grawerowaniu, wg przyspieszenia
MAX_STEP = 63                            # największy odstęp linii, jaki płytka robi sama


def distance(v: int) -> bytes:
    """Odległość: a-y to 1-25, |a-|z to 26-51, trzy cyfry to 52-254, każde z to 255."""
    if v < 0:
        raise ValueError(v)
    out, v = b"z" * (v // 255), v % 255
    if v >= 52:
        return out + b"%03d" % v
    if v > 25:
        out, v = out + b"|", v - 25
    return out + (bytes([96 + v]) if v else b"")


def crc(data: bytes) -> int:
    """Suma kontrolna 1-Wire (Dallas CRC-8) z 30 znaków paczki."""
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = c >> 1 ^ (0x8C if c & 1 else 0)
    return c


# ------------------------------------------------------------ prędkość
def accel(speed: float, raster=False, horizontal=True) -> int:
    if speed <= 25.4:
        return 1
    if speed <= 60:
        return 2
    if raster and horizontal:
        return 2 if speed < 127 else 3 if speed <= 320 else 4
    return 3 if speed < 127 else 4


def slow_mode(board: str, speed: float) -> bool:
    """Tryb dla małych prędkości (litera C na końcu kodu)."""
    return board in ("M2", "M3", "B2") and speed < 7


def _line(board: str, a: int, slow: bool) -> tuple[float, float]:
    """Wartość licznika = b + m * czas kroku [ms]."""
    if board in _OLD or board == "B2":
        b = {3: 896.0, 4: 1024.0}.get(a, 784.0)
        m = 2000.0 if board in _OLD else 24240.0
        return (b, m / 12) if slow else (b, m)
    return (8.0, 1010.0) if slow else ({3: 5632.0, 4: 6144.0}.get(a, 5120.0), 12120.0)


def _u16(v: float) -> str:
    n = min(65535, max(0, int(v)))
    return f"{n >> 8:03d}{n & 255:03d}"


def min_speed(board: str, raster=False) -> float:
    """Najmniejsza prędkość, jaką da się zapisać w kodzie."""
    b, m = _line(board, 1, not raster and slow_mode(board, 0.0))
    return math.ceil(25.4 * m / (65535 - b) * 100) / 100


def speed_ok(board: str, speed: float, raster=False) -> bool:
    """Czy płytka zna taką prędkość. B2 nie potrafi jechać między 7 a 9,51 mm/s."""
    if speed > (RASTER_MAX if raster else VECTOR_MAX):
        return False
    b, m = _line(board, accel(speed, raster), not raster and slow_mode(board, speed))
    return speed > 0 and b + m * 25.4 / speed <= 65535


def speed_code(board: str, speed: float, step: int = 0, horizontal=True) -> bytes:
    """Kod prędkości. step > 0 oznacza grawerowanie z takim odstępem linii."""
    t = 25.4 / speed                                         # czas jednego kroku [ms]
    slow = not step and slow_mode(board, speed)
    a = 1 if slow else accel(speed, bool(step), horizontal)
    b, m = _line(board, a, slow)
    head = _u16(65536 - (b + m * t)) + str(a)
    if step:
        return f"V{head}G{step:03d}".encode()
    if board in _NO_DIAGONAL:
        return f"CV{head}{'C' * slow}".encode()
    n = min(int(speed) + 1, 128)
    return f"CV{head}{n:03d}{_u16(DIAGONAL * m * t / n)}{'C' * slow}".encode()


def code_speed(board: str, value: int, a: int, slow: bool) -> float:
    """Prędkość [mm/s] z odczytanego kodu."""
    b, m = _line(board, a, slow)
    t = (65536 - value - b) / m
    return 25.4 / t if t > 0 else 0.0


# ------------------------------------------------------------ odczyt strumienia
class Decoder:
    """Rozumie strumień tak jak płytka i śledzi położenie głowicy.

    move(x0, y0, x1, y1, laser, speed) dostaje każdy ruch; speed = 0 oznacza szybki przejazd.
    turn(x, y, speed, poziomo) - nawrót przy grawerowaniu, głowica wyjeżdża wtedy poza wzór."""

    def __init__(self, board="M2", move=None, turn=None, home=None):
        self.board, self.x, self.y = board, 0, 0
        self.move, self.turn, self.homed = move or (lambda *a: None), turn or (lambda *a: None), home or (lambda: None)
        self.pause, self.unknown = False, ""
        self.reset()

    def reset(self) -> None:
        self.compact = self.finished = self.laser = self.left = self.top = False
        self.x_on = self.y_on = self.hmajor = False
        self.dx = self.dy = self.step = self.value = 0
        self.a, self.slow, self.leave, self.digits, self.want = 1, False, "", "", ""
        self.bar = False

    @property
    def speed(self) -> float:
        return code_speed(self.board, self.value, self.a, self.slow)

    def packet(self, data: bytes) -> None:
        """Jedna paczka. Po P reszta paczki już się nie liczy, chyba że jest tam drugie P."""
        p = 0
        for b in data:
            c = chr(b)
            if c == "I":
                self.reset()
                self.pause = False
                p = 0
            elif c == "P":
                p += 1
                if p == 2:
                    self.x = self.y = self.dx = self.dy = 0
                    self.finished = True
                    self.homed()
                elif self.compact or self.pause:
                    self.pause = not self.pause
                else:
                    self._go(0.0)
            elif not p and not self.finished:
                self._char(b, c)

    def _go(self, speed: float) -> None:
        if self.dx or self.dy:
            x, y = self.x + (-self.dx if self.left else self.dx), self.y + (-self.dy if self.top else self.dy)
            self.dx = self.dy = 0
            self.move(self.x, self.y, x, y, self.laser and speed > 0, speed)
            self.x, self.y = x, y

    def _add(self, n: int) -> None:
        self.dx += n * self.x_on
        self.dy += n * self.y_on

    def _number(self, c: str) -> None:
        self.digits += c
        n = len(self.digits)
        if self.want == "S":
            self.want, self.leave, self.digits = "", "mode" + c, ""
        elif self.want == "V":
            if n == 7:
                self.value, self.a = int(self.digits[:3]) << 8 | int(self.digits[3:6]), int(c)
            elif n == 16:
                self.want = self.digits = ""
        elif self.want == "G":
            if n == 3:
                self.step, self.want, self.digits = int(self.digits), "", ""
        elif self.want == "W":
            if n == 3:
                self.want = self.digits = ""
        elif n == 3:
            self._add(int(self.digits))
            self.digits = ""

    def _char(self, b: int, c: str) -> None:
        if c.isdigit():
            self._number(c)
            return
        self.digits, self.want = "", ""
        if c == "|":
            self._add(25)
            self.bar = True
            return
        if "a" <= c <= "z":
            self._add(b - 96 if c != "z" or self.bar else 255)
            self.bar = False
            return
        self.bar = False
        if self.compact:
            self._go(self.speed)
        if c in "BTRL":
            self._direction(c)
        elif c == "M":
            self.x_on = self.y_on = True
        elif c in "DU":
            self.laser = c == "D"
        elif c == "N":
            if not self.compact:
                self._go(0.0)
            self.compact = self.laser = False
        elif c == "C":
            self.slow = self.value > 0
        elif c == "V":
            self.want, self.step, self.slow = "V", 0, False
        elif c in "GWS":
            if c == "S" and not self.compact:
                self._go(0.0)                                 # szybki przejazd między N i SE
            self.want = c
        elif c in "F@":
            self.leave = c
        elif c == "E":
            self._execute()
        else:
            self.unknown += c

    def _direction(self, c: str) -> None:
        horizontal = c in "BT"
        old = self.left if horizontal else self.top
        new = c in "TL"
        if horizontal:
            self.left = new
        else:
            self.top = new
        self.x_on, self.y_on = horizontal, not horizontal
        if self.compact and self.step and new != old and horizontal == self.hmajor:
            v, x, y = self.speed, self.x, self.y              # płytka sama przechodzi do następnej linii
            if horizontal:
                self.y += -self.step if self.top else self.step
            else:
                self.x += -self.step if self.left else self.step
            self.laser = False
            self.turn(x, y, v, horizontal, old)
            self.move(x, y, self.x, self.y, False, v)

    def _execute(self) -> None:
        """Litera E: S1E zaczyna program, SE wraca do niego albo kończy (po F lub @)."""
        how, self.leave = self.leave, ""
        if how == "mode1":
            self.compact, self.hmajor = True, self.x_on
        elif how == "F":
            self.finished = True
        elif how == "@":
            self.step = self.value = 0
            self.slow = False
        elif not how:
            self.compact = True
        self.laser = False
