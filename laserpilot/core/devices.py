"""Profile urządzeń i ustawienia programu (JSON w katalogu użytkownika)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from ..i18n import tr
from . import geometry as g


def config_dir() -> Path:
    base = os.environ.get("LASERPILOT_HOME")
    d = Path(base) if base else Path.home() / ".laserpilot"
    d.mkdir(parents=True, exist_ok=True)
    return d


KINDS = {"ruida": "Ruida", "grbl": "GRBL (grblHAL, FluidNC)", "m2": "M2 Nano, M3 Nano (K40)",
         "gcc": "GCC LaserPro Spirit"}
# motion: ruch ręczny i odczyt pozycji; control: pauza i STOP; files/params: pamięć sterownika
ABILITIES = {"ruida": ("motion", "control", "files", "params"), "grbl": ("motion", "control", "params"),
             "m2": ("motion", "control"), "gcc": ()}


@dataclass
class Device:
    name: str = "Ruida 644xG"
    kind: str = "ruida"                 # ruida | grbl | m2 | gcc
    model: str = "RDC6442G / RDC6442S / RDC6445 (644x)"
    link: str = "usb"                   # ruida: usb | udp | tcp | sim; grbl: usb | tcp | sim; m2: usb | sim; gcc: printer | lpt | sim
    port: str = ""                      # COMx; puste = wykryj układ FTDI
    host: str = "192.168.1.100"
    magic: int = -1                     # -1 = automatycznie / wg modelu
    width: float = 900.0
    height: float = 600.0
    origin_right: bool = True           # zero maszyny po prawej stronie
    origin_front: bool = False          # zero maszyny z przodu (bliżej operatora)
    lasers: int = 1                     # liczba laserów sterowanych osobno (1-4)
    has_z: bool = False
    z_invert: bool = False
    z_table: bool = True                # oś Z podnosi stół; False = opuszcza głowicę
    z_range: float = 10.0               # najdalej tyle może się przesunąć w trakcie zadania [mm]
    max_power: float = 80.0             # ostrzeżenie powyżej tej mocy
    jog_speed: float = 100.0
    frame_speed: float = 200.0
    z_speed: float = 10.0
    rapid_speed: float = 500.0          # tylko do szacowania czasu
    acc_rapid: float = 3000.0
    acc_cut: float = 1000.0
    acc_scan: float = 10000.0
    corner_speed: float = 20.0
    head_dx: float = 0.0                # wskaźnik laserowy względem wiązki
    head_dy: float = 0.0
    scan_offsets: list = field(default_factory=list)   # [[prędkość, przesunięcie mm], ...]
    rotary: bool = False
    rotary_axis: str = "y"
    rotary_kind: str = "chuck"          # chuck | roller
    rotary_mm_per_rev: float = 100.0
    rotary_diameter: float = 50.0       # średnica przedmiotu
    rotary_roller: float = 50.0         # średnica rolki
    cam_index: int = -1
    cam_h: list = field(default_factory=list)          # homografia 3x3 (9 liczb): obraz (po korekcji) -> dokument
    cam_size: list = field(default_factory=list)       # rozdzielczość, do której odnosi się homografia
    cam_lens: dict = field(default_factory=dict)       # korekcja obiektywu szerokokątnego (core/lens.py)
    # kamera na głowicy i znaczniki druku (osie dokumentu: X w prawo, Y w stronę operatora)
    head_cam_index: int = -1            # -2 = kamera symulowana
    head_cam: list = field(default_factory=list)       # macierz 2x2: mm na piksel
    head_cam_size: list = field(default_factory=list)  # rozdzielczość podczas kalibracji
    cam_dx: float = 0.0                 # środek obrazu względem plamki lasera
    cam_dy: float = 0.0
    cam_offset_ok: bool = False         # offset wpisany lub zmierzony
    cam_delay: int = 300                # uspokojenie głowicy przed zdjęciem [ms]
    cam_speed: float = 150.0
    cut_dx: float = 0.0                 # ręczna korekta linii cięcia względem znaczników
    cut_dy: float = 0.0
    mark_kind: str = "disc"
    mark_size: float = 6.0
    mark_tol: float = 30.0              # dopuszczalna różnica wielkości [%]
    mark_dark: bool = True
    mark_reach: float = 40.0            # zasięg szukania wokół spodziewanego miejsca [mm]
    mark_fit: str = "auto"
    # GCC LaserPro: połączenie jednokierunkowe, prędkości w procentach maksymalnej
    printer: str = ""                   # kolejka drukarki Windows
    printer_ok: str = ""                # kolejka potwierdzona przez użytkownika
    max_speed: float = 1524.0           # 100 % prędkości [mm/s]
    gcc_x0: float = 50.0                # lewy brzeg stołu w układzie maszyny [mm]
    gcc_raster: bool = False            # grawerowanie rastrem zamiast liniami
    # GRBL
    baud: int = 115200
    tcp_port: int = 23
    grbl_smax: float = 1000.0           # wartość S przy 100 % mocy ($30)
    grbl_air: str = "M8"                # polecenie nadmuchu: M8 | M7 | "" (brak)
    grbl_home: bool = True              # maszyna ma krańcówki i bazowanie ($22)
    grbl_x0: float = 0.0                # współrzędne rogu stołu, w którym leży zero profilu
    grbl_y0: float = 0.0
    grbl_origin: list = field(default_factory=list)    # punkt użytkownika zapamiętany przez program (także M2)
    grbl_vmax: float = 0.0              # największa prędkość osi ($110, $111) [mm/s]; 0 = jeszcze nieodczytana
    # płytki Lihuiyu (M2 Nano i pokrewne)
    board: str = "M2"                   # M2 | M3 | M1 | M | B2 | B1 | B | A
    m2_power: str = "knob"              # knob: pokrętło na maszynie | pulse: impulsy lasera | pwm: moc z M3 Nano
    m2_jump: bool = True                # szybkie przejazdy między konturami bez zatrzymywania programu
    m2_scale_x: float = 1.0             # korekta wymiaru, np. po wymianie paska
    m2_scale_y: float = 1.0

    @classmethod
    def from_dict(cls, d):
        ok = {f.name for f in fields(cls)}
        if d.get("laser2") and "lasers" not in d:       # profile sprzed wersji 0.6.0
            d = {**d, "lasers": 2}
        return cls(**{k: v for k, v in d.items() if k in ok})

    @property
    def job_z(self) -> bool:
        """Czy oś Z może się ruszać w trakcie zadania."""
        return self.has_z and self.kind in ("ruida", "grbl")

    def z_machine(self, depth: float) -> float:
        """Ognisko niżej o depth mm -> przesunięcie osi Z w układzie sterownika.

        „W górę” znaczy to samo, co przycisk Z+ w panelu Ruch. Podniesiony stół i opuszczona głowica
        tak samo zagłębiają ognisko w materiał."""
        return depth * (1 if self.z_table else -1) * (-1 if self.z_invert else 1) + 0.0

    def can(self, what: str) -> bool:
        """Co sterownik potrafi zrobić na polecenie programu."""
        return what in ABILITIES.get(self.kind, ())

    @property
    def bounded(self) -> bool:
        """Czy położenie głowicy na stole jest pewne. Bez bazowania zero jest tam, gdzie ją włączono."""
        return self.kind != "grbl" or self.grbl_home

    @property
    def soft_origin(self) -> bool:
        """Czy punkt użytkownika pamięta program, a nie sterownik."""
        return self.kind in ("grbl", "m2")

    def speed_pct(self, v: float) -> float:
        return v / max(1.0, self.max_speed) * 100

    def speed_text(self, v: float, unit=True) -> str:
        """Prędkość w jednostkach tej maszyny."""
        if self.kind == "gcc":
            return f"{round(self.speed_pct(v), 1):g}" + " %" * unit
        return f"{v:g}" + " mm/s" * unit

    # dokument (lewy-tylny róg, Y w dół) <-> maszyna
    def to_machine(self, x, y):
        return (self.width - x if self.origin_right else x,
                self.height - y if self.origin_front else y)

    from_machine = to_machine            # przekształcenie jest swoją odwrotnością

    def dir_to_machine(self, dx, dy):
        return (-dx if self.origin_right else dx, -dy if self.origin_front else dy)

    def rotary_scale(self) -> float:
        """Przez ile mnożyć oś obrotnicy, aby wymiar na obwodzie był prawdziwy."""
        if not self.rotary:
            return 1.0
        d = self.rotary_diameter if self.rotary_kind == "chuck" else self.rotary_roller
        return self.rotary_mm_per_rev / (g.math.pi * max(0.1, d))

    def scan_run(self, speed: float, horizontal=True) -> float:
        """Rozbieg poza grawerowanym polem [mm]."""
        if self.kind == "m2":
            from ..lihuiyu.codes import MIL, RUN, accel
            return RUN[accel(speed, True, horizontal)] * MIL
        return speed * speed / (2 * self.acc_scan)

    def scan_offset(self, speed: float) -> float:
        t = sorted((float(a), float(b)) for a, b in self.scan_offsets)
        if not t:
            return 0.0
        if speed <= t[0][0]:
            return t[0][1] * speed / t[0][0] if t[0][0] > 0 else t[0][1]
        for (s0, o0), (s1, o1) in zip(t, t[1:]):
            if speed <= s1:
                return o0 + (o1 - o0) * (speed - s0) / ((s1 - s0) or 1)
        return t[-1][1]


def new_device(kind: str, n: int = 1) -> Device:
    """Profil z typowymi wartościami dla danego rodzaju sterownika."""
    if kind == "gcc":
        return Device(name=f"GCC Spirit {n}", kind="gcc", link="printer", width=640.0, height=460.0,
                      origin_right=False, max_power=100.0, rapid_speed=1000.0, frame_speed=150.0,
                      acc_cut=5000.0, acc_scan=20000.0)
    if kind == "grbl":
        return Device(name=f"GRBL {n}", kind="grbl", width=400.0, height=400.0, origin_right=False, origin_front=True,
                      max_power=100.0, jog_speed=50.0, frame_speed=50.0, rapid_speed=100.0, acc_rapid=1000.0,
                      acc_cut=1000.0, acc_scan=1000.0, corner_speed=10.0, cam_speed=50.0, z_table=False, z_speed=5.0)
    if kind == "m2":
        return Device(name=f"K40 M2 Nano {n}", kind="m2", width=300.0, height=200.0, origin_right=False, max_power=70.0,
                      rapid_speed=138.0, frame_speed=100.0, acc_rapid=3000.0, acc_cut=3000.0, corner_speed=100.0,
                      cam_speed=100.0)
    return Device(name=f"Ruida {n}")


def adopt_grbl(dev: Device, s: dict[int, float]) -> list[str]:
    """Przejmuje do profilu to, co sterownik GRBL mówi o maszynie ($$). Zwraca opis ważnych zmian."""
    out = []
    if s.get(30, 0) > 0 and abs(s[30] - dev.grbl_smax) > 0.5:
        dev.grbl_smax = s[30]
        out.append(tr("pełna moc to S{a:g} ($30)", a=s[30]))
    if 22 in s and dev.grbl_home != bool(s[22]):
        dev.grbl_home = bool(s[22])
        out.append(tr("bazowanie jest włączone ($22)") if s[22] else tr("bazowanie jest wyłączone ($22)"))
    v, a = ([s[k] for k in ks if s.get(k, 0) > 0] for ks in ((110, 111), (120, 121)))
    if len(v) == 2:
        dev.grbl_vmax = dev.rapid_speed = round(max(1.0, min(v) / 60), 1)
    if len(a) == 2:
        dev.acc_rapid = dev.acc_cut = dev.acc_scan = max(10.0, min(a))
    return out


def lightburn_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "LightBurn"


def _number(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return v if lo <= v <= hi else default


def _scan_table(d) -> list:
    """Tabela korekty skanu. Nazwy pól nie są opisane, więc szukamy par prędkość + przesunięcie."""
    for k, v in d.items():
        if isinstance(v, dict) and (t := _scan_table(v)):
            return t
        if not isinstance(v, list) or not re.search(r"(?i)reverse|scan|offset|shift", str(k)):
            continue
        out = []
        for e in v:
            a = b = None
            if isinstance(e, dict):
                for n, x in e.items():
                    if re.search(r"(?i)speed", str(n)):
                        a = x
                    elif re.search(r"(?i)offset|shift|comp|interval|value", str(n)):
                        b = x
            elif isinstance(e, list) and len(e) == 2:
                a, b = e
            a, b = _number(a, 0.01, 5000, None), _number(b, -5, 5, None)
            if a is not None and b is not None:
                out.append([a, round(b * 2, 4)])      # LightBurn wpisuje połowę zmierzonej odległości
        if out:
            return sorted(out)
    return []


def from_lightburn(d: dict) -> tuple[Device, list[str]]:
    """Profil maszyny z listy urządzeń LightBurna i lista rzeczy, których nie przeniesiono."""
    ctl, name = str(d.get("Name") or ""), str(d.get("DisplayName") or d.get("Name") or "Laser")
    t, notes = str(d.get("Type") or "Serial").lower(), []
    dev = Device(name=name, width=_number(d.get("Width"), 10, 20000, 900.0),
                 height=_number(d.get("Height"), 10, 20000, 600.0), origin_right=bool(d.get("MirrorX")),
                 origin_front=not d.get("MirrorY"),
                 link="usb" if any(x in t for x in ("serial", "usb", "packet")) else "udp")
    if "grbl" in ctl.lower():
        base = new_device("grbl")
        base.name, base.width, base.height = dev.name, dev.width, dev.height
        base.origin_right, base.origin_front = dev.origin_right, dev.origin_front
        base.link = "usb" if dev.link == "usb" else "tcp"
        smax = next((v for k, v in d.items() if re.fullmatch(r"(?i)s.?(value)?.?max", str(k))), None)
        base.grbl_smax = _number(smax, 1, 1e6, 1000.0)
        dev = base
        if dev.link == "usb":
            notes.append(tr("wybierz port COM w Urządzeniach"))
    elif "ruida" not in (ctl + name).lower():
        dev.kind = ""                                # tego sterownika program jeszcze nie obsługuje
        return dev, [tr("sterownik {a} nie jest jeszcze obsługiwany", a=ctl or "?")]
    if dev.link in ("udp", "tcp"):
        ip = re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", json.dumps(d))
        if ip:
            dev.host = ip[0]
        else:
            notes.append(tr("wpisz adres IP sterownika"))
    if scan := _scan_table(d):
        if d.get("ReverseIntervalCompensation", True):
            dev.scan_offsets = scan
            notes.append(tr("korekta skanu: {a} prędkości, sprawdź ją na próbce", a=len(scan)))
        else:
            notes.append(tr("korekta skanu była wyłączona, pominięto ją"))
    if d.get("EnableProcessOffset"):
        notes.append(tr("przesunięcie wskaźnika X {a:g}, Y {b:g} mm wpisz w Urządzeniach",
                        a=_number(d.get("ProcessOffsetX"), -1e4, 1e4, 0), b=_number(d.get("ProcessOffsetY"), -1e4, 1e4, 0)))
    if d.get("EnableLaser2Offset"):
        notes.append(tr("przesunięcie drugiego lasera"))
    return dev, notes


def lightburn_profile() -> Device | None:
    """Wczytuje rozmiar stołu i położenie zera z LightBurna, jeśli jest zainstalowany."""
    try:
        s = (lightburn_dir() / "prefs.ini").read_text(encoding="utf-8", errors="replace")
        i = s.index('"DeviceList"')
        lst, _ = json.JSONDecoder().raw_decode(s[s.index("[", i):])
    except (OSError, ValueError):
        return None
    for d in lst:
        if isinstance(d, dict) and (dev := from_lightburn(d)[0]).kind:
            return dev
    return None


class Settings:
    def __init__(self):
        self.file = config_dir() / "ustawienia.json"
        self.devices: list[Device] = []
        self.current = 0
        self.ui: dict = {}
        self.load()

    def load(self):
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
            self.devices = [Device.from_dict(x) for x in d.get("devices", [])]
            self.current = int(d.get("current", 0))
            self.ui = d.get("ui", {})
        except (OSError, ValueError, TypeError):
            pass
        if not self.devices:
            self.devices = [lightburn_profile() or Device(),
                            Device(name=tr("Symulator (bez maszyny)"), link="sim", host="127.0.0.1")]
        self.current = min(max(0, self.current), len(self.devices) - 1)

    def save(self):
        data = json.dumps({"devices": [asdict(d) for d in self.devices], "current": self.current,
                           "ui": self.ui}, ensure_ascii=False, indent=1)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(data, encoding="utf-8")
        os.replace(tmp, self.file)

    @property
    def device(self) -> Device:
        return self.devices[self.current]
