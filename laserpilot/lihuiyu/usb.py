"""Układ CH341 w trybie EPP 1.9, przez który komputer rozmawia z płytkami Lihuiyu.

Dwie drogi, zależnie od sterownika zainstalowanego w Windows:
- oryginalny sterownik producenta (ten od LaserDRW), wywoływany bezpośrednio,
- libusb: sterownik zalecany przez K40 Whisperer (libusb-win32) albo WinUSB.
Budowa poleceń dla oryginalnego sterownika pochodzi z programu MeerK40t (licencja MIT).
"""
from __future__ import annotations

import struct
import sys

from ..core.job import LinkError
from ..i18n import tr

VID, PID = 0x1A86, 0x5512                # CH341 w trybie równoległym; płytki GRBL mają inny numer (7523)
STATUS, DATA = 0xA0, 0xA6
TIMEOUT = 1500                           # [ms]


def _lost(e) -> LinkError:
    return LinkError(tr("Błąd połączenia USB z płytką: {e}", e=e))


class LibUsb:
    """Sterownik libusb-win32, libusbK albo WinUSB."""

    def __init__(self, dev, kind: str):
        import usb.core
        import usb.util
        self.dev, self.err, self.name = dev, usb.core.USBError, f"USB ({kind})"
        try:
            try:
                dev.set_configuration()
            except (self.err, NotImplementedError):
                pass                     # bywa już ustawiona
            usb.util.claim_interface(dev, 0)
            dev.ctrl_transfer(0x40, 0xB1, 0x0102, 0, None, TIMEOUT)
        except BaseException:
            usb.util.dispose_resources(dev)
            raise

    def send(self, packet: bytes) -> None:
        """Paczka 32 bajtów; układ przyjmuje najwyżej 31 bajtów po każdym znaczniku A6."""
        data = b"".join(bytes([DATA]) + packet[i:i + 31] for i in range(0, len(packet), 31))
        try:
            self.dev.write(0x02, data, TIMEOUT)
        except self.err as e:
            raise _lost(e) from e

    def status(self) -> int:
        try:
            self.dev.write(0x02, bytes([STATUS]), TIMEOUT)
            r = self.dev.read(0x82, 6, TIMEOUT)
        except self.err as e:
            raise _lost(e) from e
        return r[1] if len(r) > 1 else 0

    def close(self) -> None:
        import usb.util
        try:
            usb.util.release_interface(self.dev, 0)
        except (self.err, NotImplementedError):
            pass
        usb.util.dispose_resources(self.dev)


class Wch:
    """Oryginalny sterownik CH341 producenta układu (CH341WDM), bez pośrednictwa pliku DLL."""
    IOCTL = 0x223CD0

    def __init__(self, path: str):
        import ctypes
        from ctypes import wintypes as w
        self.ct, self.name = ctypes, "USB (CH341)"
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = w.HANDLE
        k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
        k.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID, w.DWORD,
                                      ctypes.POINTER(w.DWORD), w.LPVOID]
        k.CloseHandle.argtypes = [w.HANDLE]
        self.h = k.CreateFileW(path, 0xC0000000, 3, None, 3, 0x80, None)
        if self.h in (None, w.HANDLE(-1).value):
            self.h = None
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            self._io(struct.pack("<iiBBHHH", 4, 0, 0x40, 0xB1, 0x0102, 0, 0).ljust(40, b"\0"))
        except OSError:
            self.close()
            raise

    def _io(self, data: bytes) -> bytes:
        from ctypes import wintypes as w
        out, n = self.ct.create_string_buffer(320), w.DWORD(0)
        if not self.k.DeviceIoControl(self.h, self.IOCTL, data, len(data), out, 40, self.ct.byref(n), None):
            raise self.ct.WinError(self.ct.get_last_error())
        return out.raw[8:max(8, min(n.value, 320))]

    def _bulk(self, command: int, data: bytes) -> None:
        self._io(struct.pack("<ii", command, len(data)) + data.ljust(260, b"\0"))

    def send(self, packet: bytes) -> None:
        try:
            self._bulk(0x12, packet)                     # zapis EPP; znaczniki A6 dodaje sterownik
        except OSError as e:
            raise _lost(e) from e

    def status(self) -> int:
        try:
            self._bulk(0x07, bytes([STATUS]))
            r = self._io(struct.pack("<ii", 0x06, 8))
        except OSError as e:
            raise _lost(e) from e
        return r[1] if len(r) > 1 else 0

    def close(self) -> None:
        if self.h is not None:
            self.k.CloseHandle(self.h)
            self.h = None


def wch_paths() -> list[str]:
    """Urządzenia obsługiwane przez oryginalny sterownik. Niczego nie otwiera."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes as w

    class Guid(ctypes.Structure):
        _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", ctypes.c_ubyte * 8)]

    class Info(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("cls", Guid), ("inst", w.DWORD), ("res", ctypes.c_void_p)]

    class Key(ctypes.Structure):
        _fields_ = [("fmt", Guid), ("pid", w.ULONG)]
    group = Guid(0x77989ADF, 0x06DB, 0x4025, (ctypes.c_ubyte * 8)(0x92, 0xE8, 0x40, 0xD9, 0x02, 0xC0, 0x3B, 0x0A))
    prop = Guid(0xA45C254E, 0xDF1C, 0x4EFD, (ctypes.c_ubyte * 8)(0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0))
    s = ctypes.WinDLL("setupapi", use_last_error=True)
    s.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    s.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(Guid), w.LPCWSTR, w.HWND, w.DWORD]
    s.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.POINTER(Info)]
    s.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    s.SetupDiGetDevicePropertyW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Info), ctypes.POINTER(Key),
                                            ctypes.POINTER(w.ULONG), ctypes.c_void_p, w.DWORD,
                                            ctypes.POINTER(w.DWORD), w.DWORD]
    h = s.SetupDiGetClassDevsW(ctypes.byref(group), None, None, 2)       # tylko podłączone
    if h in (None, ctypes.c_void_p(-1).value):
        return []
    out, i, info = [], 0, Info(size=ctypes.sizeof(Info))

    def text(pid: int) -> str:
        buf, kind, need = ctypes.create_string_buffer(1024), w.ULONG(), w.DWORD()
        ok = s.SetupDiGetDevicePropertyW(h, ctypes.byref(info), ctypes.byref(Key(prop, pid)), ctypes.byref(kind), buf,
                                         len(buf), ctypes.byref(need), 0)
        return buf.raw[:need.value].decode("utf-16-le", "replace") if ok else ""
    try:
        while s.SetupDiEnumDeviceInfo(h, i, ctypes.byref(info)):
            i += 1
            path = text(16).split("\0")[0]
            if path and f"VID_{VID:04X}&PID_{PID:04X}" in text(3).upper():
                out.append(r"\\?\GLOBALROOT" + path)
    finally:
        s.SetupDiDestroyDeviceInfoList(h)
    return out


def libusb_devices() -> list[tuple]:
    """Układy widziane przez libusb: (urządzenie, nazwa sterownika). Niczego nie otwiera."""
    try:
        import usb.core
        from usb.backend import libusb0, libusb1
    except ImportError:
        return []

    def bundled():
        import libusb_package
        return libusb1.get_backend(find_library=libusb_package.find_library)
    out = []
    for name, get in (("libusb-win32", libusb0.get_backend), ("WinUSB", bundled)):
        try:
            b = get()
            if b is not None:
                out += [(d, name) for d in usb.core.find(find_all=True, idVendor=VID, idProduct=PID, backend=b)]
        except (ImportError, OSError, usb.core.USBError, ValueError, NotImplementedError):
            continue
    return out


def open_board():
    """Otwiera jedyną podłączoną płytkę."""
    paths, devs = wch_paths(), libusb_devices()
    if len(paths) > 1 or not paths and max([sum(n == k for _, n in devs) for _, k in devs], default=0) > 1:
        raise LinkError(tr("Do komputera jest podłączonych kilka układów CH341. Zostaw tylko laser i połącz się "
                           "jeszcze raz."))
    why = ""
    for path in paths:
        try:
            return Wch(path)
        except OSError as e:
            why = str(e)
    for dev, name in devs:
        try:
            return LibUsb(dev, name)
        except Exception as e:           # noqa: BLE001 - biblioteka zgłasza różne błędy zależnie od sterownika
            why = str(e)
    if paths or devs:
        raise LinkError(tr("Płytka jest podłączona, ale nie można się z nią połączyć. Zamknij inne programy do lasera "
                           "i sprawdź sterownik USB: CH341 z płyty od lasera albo ten z instalatora K40 Whisperer. ({e})",
                           e=why))
    raise LinkError(tr("Nie znaleziono płytki Lihuiyu na USB. Sprawdź kabel i zasilanie lasera, a przy pierwszym "
                       "połączeniu zainstaluj sterownik USB: CH341 z płyty od lasera albo ten z instalatora K40 "
                       "Whisperer."))
