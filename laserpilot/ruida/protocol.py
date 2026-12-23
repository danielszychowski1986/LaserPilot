"""Kodowanie protokołu Ruida (liczby 7-bitowe, "swizzle", polecenia).

Fakty o protokole pochodzą z publicznej inżynierii wstecznej (MeerK40t - MIT,
ruida-pa - MIT). Wszystkie współrzędne w protokole są w mikrometrach,
prędkości w µm/s, czasy w µs, moc to 14 bitów = 100 %.
"""
from __future__ import annotations

ACK, ERR, ENQ, NAK = 0xCC, 0xCD, 0xCE, 0xCF
EOF = b"\xD7"

PORT_CMD = 50200          # sterownik nasłuchuje (polecenia, UDP lub TCP)
PORT_CMD_LOCAL = 40200    # stąd musi wysyłać komputer (UDP)
PORT_KEYS = 50207         # klawisze panelu, bez szyfrowania
PORT_KEYS_LOCAL = 40207

CHUNK = 1024              # maks. danych w jednym pakiecie
MAX_REL = 8191            # maks. ruch względny [µm] (14 bitów ze znakiem)

# Znane wartości "magic". Po UDP/TCP i tak są wykrywane z bajtu ACK.
MAGIC_DEFAULT = 0x88
KNOWN_MAGIC = (0x88, 0x11, 0x38)

MODELS = {
    "Automatycznie": None,
    "RDC6442G / RDC6442S / RDC6445 (644x)": 0x88,
    "RDC6432 / RDC6332 / RDLC320": 0x88,
    "RDC6563F / RDC658x": 0x88,
    "RDC8445S / RDC844x": 0x88,
    "RDC634XG (starsze)": 0x11,
    "Inny wariant (0x38)": 0x38,
}


# ---------------------------------------------------------------- swizzle
def _swap(b: int) -> int:
    """Zamiana bitu 7 z bitem 0."""
    return (b & 0x7E) | ((b & 1) << 7) | (b >> 7)


def swizzle_table(magic: int) -> bytes:
    return bytes(((_swap(b) ^ magic) + 1) & 0xFF for b in range(256))


def unswizzle_table(magic: int) -> bytes:
    return bytes(_swap(((b - 1) & 0xFF) ^ magic) for b in range(256))


class Swizzler:
    def __init__(self, magic: int = MAGIC_DEFAULT):
        self.set_magic(magic)

    def set_magic(self, magic: int) -> None:
        self.magic = magic & 0xFF
        self._enc = swizzle_table(self.magic)
        self._dec = unswizzle_table(self.magic)

    def encode(self, data: bytes) -> bytes:
        return bytes(data).translate(self._enc)

    def decode(self, data: bytes) -> bytes:
        return bytes(data).translate(self._dec)


def magic_from_ack(raw: int) -> int:
    """Sterownik odpowiada zaszyfrowanym bajtem ACK (0xCC) - z niego wynika magic."""
    return ((raw - 1) & 0xFF) ^ _swap(ACK)


def guess_magic(data: bytes) -> int:
    """Magic pliku .rd: najczęstszy bajt w pliku to zaszyfrowane zero (magic + 1)."""
    best, best_score = MAGIC_DEFAULT, -1.0
    counts = [0] * 256
    for b in data:
        counts[b] += 1
    order = sorted(range(256), key=lambda b: -counts[b])[:6]
    for raw in dict.fromkeys([*order, *(m + 1 for m in KNOWN_MAGIC)]):
        magic = (raw - 1) & 0xFF
        dec = bytes(data[:4000]).translate(unswizzle_table(magic))
        if not dec or dec[0] < 0x80:
            continue
        cmds = split_commands(dec)
        known = sum(1 for c in cmds if _known_length(c))
        score = known / max(1, len(cmds))
        if score > best_score + 1e-9:
            best, best_score = magic, score
    return best


# ---------------------------------------------------------------- liczby
def enc14(v: int) -> bytes:
    v = int(v)
    return bytes(((v >> 7) & 0x7F, v & 0x7F))


def enc35(v: int) -> bytes:
    # 32-bitowe uzupełnienie do dwóch w pięciu bajtach 7-bitowych
    v = int(v) & 0xFFFFFFFF
    return bytes(((v >> 28) & 0x7F, (v >> 21) & 0x7F, (v >> 14) & 0x7F,
                  (v >> 7) & 0x7F, v & 0x7F))


def dec14u(d: bytes) -> int:
    return ((d[0] & 0x7F) << 7) | (d[1] & 0x7F)


def dec14(d: bytes) -> int:
    v = dec14u(d)
    return v - 0x4000 if v & 0x2000 else v


def dec35u(d: bytes) -> int:
    v = 0
    for b in d[:5]:
        v = (v << 7) | (b & 0x7F)
    return v


def dec35(d: bytes) -> int:
    v = dec35u(d) & 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def enc_power(pct: float) -> bytes:
    return enc14(round(max(0.0, min(100.0, pct)) * 16383 / 100.0))


def dec_power(d: bytes) -> float:
    return dec14u(d) * 100.0 / 16383


def enc_speed(mm_s: float) -> bytes:
    return enc35(round(mm_s * 1000))


def enc_time(ms: float) -> bytes:
    return enc35(round(ms * 1000))


def enc_color(rgb: tuple[int, int, int]) -> bytes:
    r, g, b = rgb
    return enc35((b << 16) | (g << 8) | r)


# ---------------------------------------------------------------- polecenia
def move_abs(x: int, y: int) -> bytes:
    return b"\x88" + enc35(x) + enc35(y)


def cut_abs(x: int, y: int) -> bytes:
    return b"\xA8" + enc35(x) + enc35(y)


def _rel(dx: int, dy: int, base: int) -> bytes:
    if dy == 0:
        return bytes((base + 2,)) + enc14(dx)
    if dx == 0:
        return bytes((base + 3,)) + enc14(dy)
    return bytes((base + 1,)) + enc14(dx) + enc14(dy)


def move_rel(dx: int, dy: int) -> bytes:
    return _rel(dx, dy, 0x88)


def cut_rel(dx: int, dy: int) -> bytes:
    return _rel(dx, dy, 0xA8)


START, STOP, PAUSE, RESUME = b"\xD8\x00", b"\xD8\x01", b"\xD8\x02", b"\xD8\x03"
HOME_XY, HOME_Z, HOME_U, FOCUS_Z = b"\xD8\x2A", b"\xD8\x2C", b"\xD8\x2D", b"\xD8\x2E"
REF_MACHINE, REF_ORIGIN, REF_CURRENT = b"\xD8\x10", b"\xD8\x11", b"\xD8\x12"

# Ruch ręczny: opcja 0x00 = względem zera maszyny, 0x02 = względem bieżącej pozycji
JOG_MACHINE, JOG_CURRENT = 0x00, 0x02
JOG_AXIS = {"x": 0x00, "y": 0x01, "z": 0x02, "u": 0x03}


def jog_axis(axis: str, um: int, rel: bool = True) -> bytes:
    return bytes((0xD9, JOG_AXIS[axis], JOG_CURRENT if rel else JOG_MACHINE)) + enc35(um)


def jog_xy(x: int, y: int, rel: bool = False) -> bytes:
    return bytes((0xD9, 0x10, JOG_CURRENT if rel else JOG_MACHINE)) + enc35(x) + enc35(y)


def set_speed(mm_s: float) -> bytes:
    return b"\xC9\x02" + enc_speed(mm_s)


def get_mem(addr: int) -> bytes:
    """addr zapisywany jak w dokumentacji: bajt wysoki, bajt niski (oba < 0x80)."""
    return bytes((0xDA, 0x00, addr >> 8, addr & 0x7F))


def set_mem(addr: int, value: int) -> bytes:
    return bytes((0xDA, 0x01, addr >> 8, addr & 0x7F)) + enc35(value) * 2


MEM_STATUS, MEM_POS_X, MEM_POS_Y = 0x0400, 0x0421, 0x0431
MEM_POS_Z, MEM_POS_U = 0x0441, 0x0451
MEM_BED_X, MEM_BED_Y = 0x0026, 0x0036
MEM_DOC_COUNT, MEM_CARD_ID, MEM_VERSION = 0x0405, 0x057E, 0x057F

ST_MOVING, ST_PAUSED, ST_RUNNING = 0x01000000, 0x02, 0x01

CARD_IDS = {0x65106510: "RDC6442S", 0x90109010: "RDC8445S"}

# Klawisze panelu (port 50207): A5 50 kk = wciśnij, A5 51 kk = puść
KEY = {"x-": 0x01, "x+": 0x02, "y+": 0x03, "y-": 0x04, "pause": 0x06, "esc": 0x07,
       "origin": 0x08, "stop": 0x09, "z+": 0x0A, "z-": 0x0B, "u+": 0x0C, "u-": 0x0D,
       "frame": 0x0F}


def key_event(name: str, down: bool) -> bytes:
    return bytes((0xA5, 0x50 if down else 0x51, KEY[name]))


def file_begin(name: str) -> list[bytes]:
    clean = "".join(c for c in name.upper() if c.isascii() and (c.isalnum() or c in "-_"))[:8]
    return [b"\xE8\x02", b"\xE7\x01" + (clean or "PLIK").encode("ascii") + b"\x00"]


def file_name_query(n: int) -> bytes:
    return b"\xE8\x01" + enc14(n)


def file_run(n: int) -> bytes:
    return b"\xE8\x03" + enc14(n)


def file_delete(n: int) -> bytes:
    if n < 1:
        raise ValueError("numer pliku musi być >= 1 (0 kasuje wszystko)")
    return b"\xE8\x00" + enc14(n) + enc14(n)


# ---------------------------------------------------------------- podział strumienia
def split_commands(data: bytes) -> list[bytes]:
    """Tylko pierwszy bajt polecenia ma ustawiony najwyższy bit."""
    out, start = [], 0
    for i in range(1, len(data)):
        if data[i] & 0x80:
            out.append(data[start:i])
            start = i
    if start < len(data):
        out.append(data[start:])
    return out


_LEN = {0x80: 7, 0x88: 11, 0xA8: 11, 0x89: 5, 0xA9: 5, 0x8A: 3, 0x8B: 3, 0xAA: 3, 0xAB: 3,
        0xC0: 3, 0xC1: 3, 0xC2: 3, 0xC3: 3, 0xC4: 3, 0xC5: 3, 0xC7: 3, 0xC8: 3,
        0xD7: 1, 0xD8: 2, 0xEA: 2, 0xEB: 1, 0xF0: 1}


def _known_length(c: bytes) -> bool:
    n = _LEN.get(c[0])
    if n is not None:
        return len(c) == n
    return c[0] in (0xC6, 0xC9, 0xCA, 0xE5, 0xE6, 0xE7, 0xF1, 0xF2, 0xDA) and len(c) >= 2


def chunks(cmds, size: int = CHUNK):
    """Łączy polecenia w pakiety <= size, nigdy nie tnąc polecenia."""
    buf = bytearray()
    for c in cmds:
        if buf and len(buf) + len(c) > size:
            yield bytes(buf)
            buf = bytearray()
        buf += c
    if buf:
        yield bytes(buf)


def udp_packet(payload: bytes) -> bytes:
    s = sum(payload) & 0xFFFF
    return bytes((s >> 8, s & 0xFF)) + payload
