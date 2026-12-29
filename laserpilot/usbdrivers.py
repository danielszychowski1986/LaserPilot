"""Sterowniki Windows dla obsługiwanych laserów: co jest potrzebne, co już jest i jak to zainstalować.

Dwa sterowniki firmy WCH leżą w folderze programu, bo producent pozwala je dołączać do produktów. Licencja FTDI na to
nie pozwala, a licencji CP210x nie potwierdzono, więc te dwa program pobiera na życzenie prosto z serwera Microsoftu.
Instaluje je narzędzie Windows (pnputil), które samo sprawdza podpis cyfrowy i pyta o zgodę administratora.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .core.devices import config_dir
from .i18n import tr

MS = "https://catalog.s.download.windowsupdate.com/"
PRINTER = "GCC LaserPro Spirit"
GENERIC = "Generic / Text Only"
NO_DRIVER = 28                           # kod problemu Windows: brak sterownika
LIBUSB = ("libusb0", "libusbk", "winusb")


class DriverError(Exception):
    pass


class Cancelled(DriverError):
    pass


@dataclass(frozen=True)
class Driver:
    id: str
    name: str
    maker: str
    version: str
    usb: tuple[str, ...]                 # początki identyfikatorów urządzeń USB
    files: tuple[tuple[str, str], ...]   # SHA-256 plików INF i CAT; resztę sprawdza Windows według CAT
    page: str
    url: str = ""                        # puste = sterownik jest w folderze programu
    sha: str = ""
    size: int = 0


DRIVERS = {d.id: d for d in (
    Driver("ch341ser", "CH340 / CH341", "WCH", "4.0", ("VID_1A86&PID_7523", "VID_1A86&PID_5523", "VID_1A86&PID_7522",
                                                       "VID_1A86&PID_E523", "VID_4348&PID_5523"), (
        ("CH341SER.INF", "1bbb1dfe5e311f53c2ae3928493dd884cabc12f992c7414a9509b28bf1f729df"),
        ("CH341SER.CAT", "b5f2ef9fcdfaac86243d47b26e77bc3378cabdef18eba3e04975c6403756bd28")),
        "https://www.wch-ic.com/downloads/CH341SER_EXE.html"),
    Driver("cp210x", "CP210x", "Silicon Labs", "11.3.0.176", ("VID_10C4&PID_EA",), (
        ("silabser.inf", "73faecf059e63150c42251d277611c86fdfede4562da752ae3b5ba28aef76a57"),
        ("silabser.cat", "71389a32fa3056c553e648ae81096817a558c77be06531953b891d933958fd90")),
        "https://www.silabs.com/software-and-tools/usb-to-uart-bridge-vcp-drivers",
        MS + "c/msdownload/update/driver/drvs/2023/07/"
             "c3243804-72b1-4759-be92-419e1d136cfe_4219fddfce9ffd061ba3ac85e809b08e3db667a8.cab",
        "2a9fd8f7ceb5a704ece04838d17a5034025f6dec9226b657d0715c2c9a650a5c", 204352),
    Driver("ftdi", "FTDI", "FTDI", "2.12.36.20", ("VID_0403",), (
        ("ftdibus.inf", "9c8c5f39953965e7ac205826346898f974bd0916d487528c5d7925ba122b98a2"),
        ("ftdibus.cat", "b5376ae984033e0a503b793e31121f3208453a505bf9ac150f466690504782ef"),
        ("ftdiport.inf", "ef52d16fc306bbaab384c767e5b8c4c7babcf622099fda9cb8d9d72651760209"),
        ("ftdiport.cat", "134b692a4af2148d60c6e1874fa6e6af12507b3c5dc64a2a568e44ec1d64fe9f")),
        "https://ftdichip.com/drivers/vcp-drivers/",
        MS + "d/msdownload/update/driver/drvs/2025/10/"
             "3c6ba1b9-6ca5-4e0a-903e-d60cfcf0c09c_04780a77d96c6214457450540118639a2b542f31.cab",
        "b9d9e8d3a0de3a0d29886141db3ee87856e0a8edbbeeadaaf52c37d5a2ec51f8", 1100810),
    Driver("ch341par", "CH341 (EPP)", "WCH", "2.6", ("VID_1A86&PID_5512", "VID_4348&PID_5512"), (
        ("CH341WDM.INF", "aff699c5e15e66eaaf97477264b71354fe7d46cee48fea1cb5d43e0300d0c426"),
        ("CH341WDM.CAT", "7429d77ed1adb896ec9af9ff4608b3785d61f5c5323ba2fb5e78d46260847fd7")),
        "https://www.wch-ic.com/downloads/CH341PAR_EXE.html"))}
FOR = {"ruida": ("ftdi",), "grbl": ("ch341ser", "cp210x", "ftdi"), "m2": ("ch341par",), "gcc": ()}


# ---------------------------------------------------------------- pliki
def program_dir() -> Path:
    """Folder z LaserPilot.exe, a przy uruchamianiu ze źródeł główny folder projektu."""
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]


def folders(d: Driver) -> list[Path]:
    return [program_dir() / "sterowniki" / d.id, config_dir() / "sterowniki" / d.id]


def _sha(f: Path) -> str:
    return hashlib.sha256(f.read_bytes()).hexdigest()


def genuine(d: Driver, folder: Path) -> bool:
    try:
        return all(_sha(folder / n) == s for n, s in d.files)
    except OSError:
        return False


def local(d: Driver) -> Path | None:
    """Folder z gotowym sterownikiem na tym komputerze."""
    return next((f for f in folders(d) if genuine(d, f)), None)


def system(name: str) -> str:
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name)


def fetch(d: Driver, progress=lambda a, b: None) -> Path:
    """Pobiera sterownik z serwera Microsoftu i odkłada go obok programu, żeby następnym razem działał bez internetu."""
    with tempfile.TemporaryDirectory(prefix="laserpilot_", ignore_cleanup_errors=True) as t:
        cab, out, data = Path(t) / "s.cab", Path(t) / "p", b""
        try:
            with urllib.request.urlopen(d.url, timeout=20) as r:
                while part := r.read(65536):
                    data += part
                    progress(len(data), d.size)
                    if len(data) > d.size:
                        break
        except (OSError, ValueError) as e:
            raise DriverError(tr("Nie udało się pobrać sterownika. Sprawdź internet albo pobierz go ze strony producenta. "
                                 "({e})", e=e)) from e
        if hashlib.sha256(data).hexdigest() != d.sha:
            raise DriverError(tr("Pobrany sterownik różni się od sprawdzonego, więc nie został użyty. Pobierz go ze "
                                 "strony producenta."))
        cab.write_bytes(data)
        out.mkdir()
        subprocess.run([system("expand.exe"), str(cab), "-F:*", str(out)], capture_output=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not genuine(d, out):
            raise DriverError(tr("Nie udało się rozpakować sterownika."))
        for f in folders(d):
            try:
                shutil.copytree(out, f, dirs_exist_ok=True)
                return f
            except OSError:
                continue                 # np. program leży w Program Files
    raise DriverError(tr("Nie udało się zapisać sterownika na dysku."))


# ---------------------------------------------------------------- stan w Windows
def installed(d: Driver) -> str:
    """Najnowsza wersja sterownika dodana do Windows, puste = nie ma go."""
    store, found = Path(system("DriverStore")) / "FileRepository", []
    names = [n for n, _ in d.files if n.lower().endswith(".inf")]
    for f in store.glob(f"{names[0].lower()}_*") if store.is_dir() else ():
        inf = next(iter(f.glob("*.inf")), None)
        try:
            raw = inf.read_bytes() if inf else b""
        except OSError:
            raw = b""
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "latin-1", "replace")
        m = re.search(r"^\s*DriverVer\s*=[^,\r\n]*,\s*([\d.]+)", text, re.M | re.I)
        found.append(m[1] if m else "?")
    return max(found, key=lambda v: [int(x) for x in v.split(".") if x.isdigit()], default="")


def usb_devices() -> list[tuple[str, str, int]]:
    """Podłączone urządzenia USB: (identyfikator, usługa sterownika, kod problemu). Niczego nie otwiera."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes as w

    class Guid(ctypes.Structure):
        _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", ctypes.c_ubyte * 8)]

    class Info(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("cls", Guid), ("inst", w.DWORD), ("res", ctypes.c_void_p)]
    s, c = ctypes.WinDLL("setupapi", use_last_error=True), ctypes.WinDLL("cfgmgr32")
    s.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    s.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, w.LPCWSTR, w.HWND, w.DWORD]
    s.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.POINTER(Info)]
    s.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    s.SetupDiGetDeviceRegistryPropertyW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Info), w.DWORD, w.LPVOID,
                                                    w.LPVOID, w.DWORD, w.LPVOID]
    c.CM_Get_DevNode_Status.argtypes = [ctypes.POINTER(w.ULONG), ctypes.POINTER(w.ULONG), w.DWORD, w.ULONG]
    h = s.SetupDiGetClassDevsW(None, "USB", None, 0x06)                  # podłączone, wszystkich klas
    if h in (None, ctypes.c_void_p(-1).value):
        return []
    out, i, info = [], 0, Info(size=ctypes.sizeof(Info))

    def text(prop: int) -> str:
        buf = ctypes.create_unicode_buffer(1024)
        ok = s.SetupDiGetDeviceRegistryPropertyW(h, ctypes.byref(info), prop, None, buf, 2046, None)
        return buf.value if ok else ""
    try:
        while s.SetupDiEnumDeviceInfo(h, i, ctypes.byref(info)):
            i += 1
            status, problem = w.ULONG(), w.ULONG()
            c.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem), info.inst, 0)
            out.append((text(1).upper(), text(4), problem.value))        # identyfikator, usługa
    finally:
        s.SetupDiDestroyDeviceInfoList(h)
    return out


def state(d: Driver, devices=None) -> str:
    """'' = niepodłączone, 'none' = bez sterownika, 'libusb' = sterownik z K40 Whisperer, 'bad' = błąd, 'ok'."""
    mine = [(s.lower(), p) for i, s, p in (usb_devices() if devices is None else devices)
            if any("\\" + u in i for u in d.usb)]
    if not mine:
        return ""
    if any(p == NO_DRIVER or not s for s, p in mine):
        return "none"
    if any(p for _, p in mine):
        return "bad"
    return "libusb" if d.id == "ch341par" and any(s in LIBUSB for s, _ in mine) else "ok"


# ---------------------------------------------------------------- instalacja
def run_admin(exe: str, args: str, hwnd: int = 0, timeout: float = 180) -> int:
    """Uruchamia program Windows jako administrator (Windows pyta o zgodę) i zwraca jego kod wyjścia."""
    if sys.platform != "win32":
        raise DriverError(tr("Sterowniki można instalować tylko w systemie Windows."))
    import ctypes
    from ctypes import wintypes as w

    class Exec(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("mask", w.ULONG), ("hwnd", w.HWND), ("verb", w.LPCWSTR), ("file", w.LPCWSTR),
                    ("params", w.LPCWSTR), ("dir", w.LPCWSTR), ("show", ctypes.c_int), ("inst", w.HINSTANCE),
                    ("idlist", w.LPVOID), ("cls", w.LPCWSTR), ("key", w.HKEY), ("hot", w.DWORD), ("icon", w.HANDLE),
                    ("process", w.HANDLE)]
    s, k = ctypes.WinDLL("shell32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    s.ShellExecuteExW.argtypes = [ctypes.POINTER(Exec)]
    k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    k.CloseHandle.argtypes = [w.HANDLE]
    ctypes.WinDLL("ole32").CoInitializeEx(None, 0x6)
    e = Exec(size=ctypes.sizeof(Exec), mask=0x40 | 0x100 | 0x400, hwnd=hwnd or None, verb="runas", file=exe, params=args,
             show=0)
    if not s.ShellExecuteExW(ctypes.byref(e)) or not e.process:
        code = ctypes.get_last_error()
        if code == 1223:
            raise Cancelled(tr("Instalacja anulowana. Bez zgody administratora Windows nie zainstaluje sterownika."))
        raise DriverError(tr("Windows nie uruchomił instalacji (błąd {a}).", a=code))
    try:
        if k.WaitForSingleObject(e.process, int(timeout * 1000)):
            raise DriverError(tr("Instalacja trwa zbyt długo. Sprawdź, czy Windows nie czeka na odpowiedź w innym oknie."))
        r = w.DWORD()
        k.GetExitCodeProcess(e.process, ctypes.byref(r))
        return r.value
    finally:
        k.CloseHandle(e.process)


def install(d: Driver, hwnd: int = 0, progress=lambda a, b: None) -> str:
    """Instaluje sterownik. Zwraca opis wyniku; niepowodzenie zgłasza jako DriverError."""
    src = local(d)
    if src is None:
        if not d.url:
            raise DriverError(tr("W folderze programu brakuje plików sterownika. Rozpakuj program jeszcze raz z pobranej "
                                 "paczki."))
        src = fetch(d, progress)
    with tempfile.TemporaryDirectory(prefix="laserpilot_", ignore_cleanup_errors=True) as t:
        tmp = Path(t) / d.id             # administrator może nie widzieć dysków sieciowych użytkownika
        shutil.copytree(src, tmp)
        if not genuine(d, tmp):
            raise DriverError(tr("Pliki sterownika są uszkodzone."))
        code = run_admin(system("pnputil.exe"), f'/add-driver "{tmp}\\*.inf" /install', hwnd)
    if code not in (0, 259, 1641, 3010) or not installed(d):     # 259: dodany, ale lasera nie ma teraz w USB
        raise DriverError(tr("Windows nie zainstalował sterownika (kod {a}).", a=code))
    if code in (1641, 3010):
        return tr("Sterownik zainstalowany. Uruchom ponownie komputer.")
    if state(d):
        return tr("Sterownik zainstalowany. Możesz się połączyć.")
    return tr("Sterownik zainstalowany. Podłącz laser kablem USB i włącz go.")


# ---------------------------------------------------------------- GCC: laser jest dla Windows drukarką
def printer_ports() -> list[tuple[str, str]]:
    """Porty USB i LPT z nazwami drukarek, które już ich używają."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes as w
    f = ctypes.WinDLL("winspool.drv").EnumPortsW
    f.argtypes = [w.LPCWSTR, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.POINTER(w.DWORD)]
    need, n = w.DWORD(), w.DWORD()
    f(None, 1, None, 0, ctypes.byref(need), ctypes.byref(n))
    buf = ctypes.create_string_buffer(max(8, need.value))
    if not f(None, 1, buf, need.value, ctypes.byref(need), ctypes.byref(n)):
        return []
    names = {(x or "").rstrip(":") for x in ctypes.cast(buf, ctypes.POINTER(w.LPWSTR))[:n.value]}
    from .gcc.port import list_printers
    used = {}
    for name, _, ports in list_printers():
        for p in ports.split(","):
            used.setdefault(p.strip().rstrip(":"), []).append(name)
    return [(x, ", ".join(used.get(x, ())))
            for x in sorted((x for x in names if re.fullmatch(r"(USB|LPT)\d+", x)), key=lambda x: (x[:3] != "USB", x))]


def add_printer(port: str, hwnd: int = 0) -> str:
    """Dodaje drukarkę „Generic / Text Only” na porcie lasera i zwraca jej nazwę."""
    from .gcc.port import list_printers
    if not re.fullmatch(r"(USB|LPT)\d+", port):
        raise DriverError(tr("Wybierz port, do którego jest podłączony laser."))
    have = {n for n, _, _ in list_printers()}
    name = next(x for x in (PRINTER, *(f"{PRINTER} {i}" for i in range(2, 100))) if x not in have)
    where = port + ":" if port.startswith("LPT") else port
    code = run_admin(system(r"WindowsPowerShell\v1.0\powershell.exe"),
                     "-NoProfile -NonInteractive -Command \"$ErrorActionPreference='Stop'; try { "
                     f"Add-PrinterDriver -Name '{GENERIC}'; "
                     f"Add-Printer -Name '{name}' -DriverName '{GENERIC}' -PortName '{where}'; exit 0 }} "
                     "catch { exit 1 }\"", hwnd)
    if code or name not in {n for n, _, _ in list_printers()}:
        raise DriverError(tr("Windows nie dodał drukarki. Dodaj ją ręcznie: Ustawienia → Bluetooth i urządzenia → "
                             "Drukarki i skanery, sterownik „Generic / Text Only”, port {a}.", a=port))
    return name
