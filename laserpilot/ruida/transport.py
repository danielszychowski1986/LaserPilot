"""Warstwa transportowa: UDP, TCP (np. RDC8445S) i USB (port COM, układ FTDI)."""
from __future__ import annotations

import socket
import time

from ..core.job import LinkError
from ..i18n import tr
from . import protocol as p


class UdpTransport:
    has_ack = True
    checksum = True

    def __init__(self, host: str, port: int = p.PORT_CMD, local_port: int = p.PORT_CMD_LOCAL):
        self.name = f"UDP {host}"
        self.addr = (host, port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind(("", local_port))
        except OSError as e:
            self.sock.close()
            raise LinkError(tr("Port UDP {local_port} jest zajęty. Zamknij LightBurn/RDWorks i "
                               "spróbuj ponownie. ({e})", local_port=local_port, e=e)) from e

    def write(self, data: bytes) -> None:
        try:
            self.sock.sendto(data, self.addr)
        except OSError as e:
            raise LinkError(tr("Nie można wysłać do {a}: {e}", a=self.addr[0], e=e)) from e

    def read(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return b""
            self.sock.settimeout(left)
            try:
                data, src = self.sock.recvfrom(4096)
            except (TimeoutError, socket.timeout):
                return b""
            except ConnectionResetError:      # Windows: ICMP "port nieosiągalny"
                continue
            except OSError as e:
                raise LinkError(str(e)) from e
            if src[0] == self._ip():
                return data

    def _ip(self) -> str:
        if not hasattr(self, "_resolved"):
            try:
                self._resolved = socket.gethostbyname(self.addr[0])
            except OSError as e:
                raise LinkError(tr("Nieznany adres {a}", a=self.addr[0])) from e
        return self._resolved

    def drain(self) -> None:
        self.sock.setblocking(False)
        try:
            while True:
                try:
                    self.sock.recvfrom(4096)
                except ConnectionResetError:
                    continue
        except OSError:
            pass

    def close(self) -> None:
        self.sock.close()


class TcpTransport:
    has_ack = True
    checksum = False

    def __init__(self, host: str, port: int = p.PORT_CMD):
        self.name = f"TCP {host}"
        try:
            self.sock = socket.create_connection((host, port), timeout=3)
        except OSError as e:
            raise LinkError(tr("Brak połączenia TCP z {host}: {e}", host=host, e=e)) from e
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def write(self, data: bytes) -> None:
        try:
            self.sock.settimeout(5)
            self.sock.sendall(data)
        except OSError as e:
            raise LinkError(tr("Utracono połączenie TCP: {e}", e=e)) from e

    def read(self, timeout: float) -> bytes:
        self.sock.settimeout(max(0.001, timeout))
        try:
            data = self.sock.recv(4096)
        except (TimeoutError, socket.timeout):
            return b""
        except OSError as e:
            raise LinkError(str(e)) from e
        if not data:
            raise LinkError(tr("Sterownik zamknął połączenie TCP"))
        return data

    def drain(self) -> None:
        while self.read(0.001):
            pass

    def close(self) -> None:
        self.sock.close()


class UsbTransport:
    """USB = wirtualny port COM. Brak sumy kontrolnej i brak ACK."""
    has_ack = False
    checksum = False

    def __init__(self, port: str, serial_obj=None):
        self.name = f"USB {port}"
        if serial_obj is None:
            import serial
            try:
                serial_obj = serial.Serial(port, 115200, timeout=0.2, write_timeout=10,
                                           rtscts=True, dsrdtr=True)
            except (OSError, ValueError) as e:
                raise LinkError(tr("Nie można otworzyć portu {port}. Sprawdź, czy nie używa go "
                                   "LightBurn/RDWorks. ({e})", port=port, e=e)) from e
        self.ser = serial_obj

    def write(self, data: bytes) -> None:
        try:
            self.ser.write(data)
        except OSError as e:
            raise LinkError(tr("Błąd zapisu USB: {e}", e=e)) from e

    def read(self, timeout: float) -> bytes:
        try:
            self.ser.timeout = max(0.001, timeout)
            first = self.ser.read(1)
            if not first:
                return b""
            return first + self.ser.read(self.ser.in_waiting or 0)
        except (OSError, TypeError) as e:
            raise LinkError(tr("Błąd odczytu USB: {e}", e=e)) from e

    def drain(self) -> None:
        try:
            self.ser.reset_input_buffer()
        except OSError:
            pass

    def close(self) -> None:
        try:
            self.ser.close()
        except OSError:
            pass


def list_serial_ports() -> list[tuple[str, str, bool]]:
    """(port, opis, czy wygląda na sterownik Ruida - układ FTDI 0403:6001)."""
    from serial.tools import list_ports
    return [(i.device, i.description or i.device, i.vid == 0x0403 and i.pid == 0x6001)
            for i in list_ports.comports()]
