"""Instalacja sterowników Windows. Testy niczego nie instalują: uruchamianie jako administrator jest podmienione."""
import hashlib
import time
from dataclasses import replace

import pytest

from laserpilot import usbdrivers as u
from laserpilot.core.devices import KINDS, Device, Settings, new_device


@pytest.fixture(autouse=True)
def safe(monkeypatch, tmp_path):
    """Żaden test nie może dotknąć Windows ani folderu programu."""
    calls = []
    monkeypatch.setenv("LASERPILOT_HOME", str(tmp_path / "dom"))
    monkeypatch.setattr(u, "run_admin", lambda exe, args, hwnd=0, timeout=180: calls.append((exe, args)) or 0)
    monkeypatch.setattr(u.urllib.request, "urlopen", lambda *a, **k: pytest.fail("test nie może pobierać z internetu"))
    return calls


def ids(d):
    return "USB\\" + d.usb[0] + ("60" if d.usb[0].endswith("EA") else "") + "&REV_0100"


def test_every_laser_kind_has_known_drivers():
    assert set(u.FOR) == set(KINDS)
    assert {x for v in u.FOR.values() for x in v} == set(u.DRIVERS)


def test_bundled_drivers_are_complete_and_unchanged():
    for d in u.DRIVERS.values():
        f = u.program_dir() / "sterowniki" / d.id
        if d.url:
            assert d.url.startswith("https://catalog.s.download.windowsupdate.com/") and len(d.sha) == 64
            continue
        assert u.genuine(d, f), d.id
        inf = next(f.glob("*.INF")).read_bytes().decode("latin-1").upper()
        for file in f.iterdir():
            assert file.name.upper() in inf, file.name
        for x in d.usb:
            assert "USB\\" + x in inf


def test_restricted_drivers_are_never_shipped():
    import zbuduj_exe
    assert set(zbuduj_exe.DRIVERS) == {d.id for d in u.DRIVERS.values() if not d.url}
    ignored = (u.program_dir() / ".gitignore").read_text(encoding="utf-8")
    assert all(f"sterowniki/{d.id}/" in ignored for d in u.DRIVERS.values() if d.url)


def test_damaged_driver_is_refused(monkeypatch, tmp_path, safe):
    d = u.DRIVERS["ch341par"]
    src = u.program_dir() / "sterowniki" / d.id
    dst = tmp_path / "p" / "sterowniki" / d.id
    dst.mkdir(parents=True)
    for f in src.iterdir():
        (dst / f.name).write_bytes(f.read_bytes())
    monkeypatch.setattr(u, "program_dir", lambda: tmp_path / "p")
    assert u.local(d) == dst
    (dst / "CH341WDM.INF").write_bytes((dst / "CH341WDM.INF").read_bytes() + b"x")
    assert u.local(d) is None
    with pytest.raises(u.DriverError):
        u.install(d)
    assert not safe


@pytest.mark.parametrize("dev, want", [
    ([], ""), ([("", 28)], "none"), ([("", 0)], "none"), ([("CH341WDM", 10)], "bad"), ([("CH341WDM", 0)], "ok"),
    ([("libusb0", 0)], "libusb"), ([("WINUSB", 0)], "libusb")])
def test_state_of_connected_board(dev, want):
    d = u.DRIVERS["ch341par"]
    other = [("USB\\VID_1A86&PID_7523&REV_0264", "CH341SER_A64", 0)]
    assert u.state(d, other + [(ids(d), s, p) for s, p in dev]) == want


def test_state_matches_right_chip():
    for d in u.DRIVERS.values():
        assert [e.id for e in u.DRIVERS.values() if u.state(e, [(ids(d), "x", 0)])] == [d.id]


@pytest.mark.parametrize("code, ok", [(0, 1), (259, 1), (3010, 1), (1, 0), (5, 0)])
def test_install_uses_windows_tool(monkeypatch, safe, code, ok):
    d = u.DRIVERS["ch341ser"]
    monkeypatch.setattr(u, "run_admin", lambda exe, args, hwnd=0: safe.append((exe, args)) or code)
    monkeypatch.setattr(u, "installed", lambda d: "4.0")
    monkeypatch.setattr(u, "usb_devices", lambda: [(ids(d), "CH341SER_A64", 0)])
    if ok:
        assert ("Uruchom ponownie" in u.install(d)) == (code == 3010)
    else:
        with pytest.raises(u.DriverError):
            u.install(d)
    (exe, args), = safe
    assert exe.lower().endswith(r"system32\pnputil.exe") and args.startswith('/add-driver "') and args.endswith('*.inf" /install')


def test_install_not_reported_when_windows_has_no_driver(monkeypatch, safe):
    monkeypatch.setattr(u, "installed", lambda d: "")
    with pytest.raises(u.DriverError):
        u.install(u.DRIVERS["ch341ser"])


def test_installed_version_is_read_from_windows_store(monkeypatch, tmp_path):
    root = tmp_path / "DriverStore" / "FileRepository"
    for i, (v, enc) in enumerate((("9.1.0.2", "utf-16"), ("11.3.0.176", "latin-1"))):
        (root / f"silabser.inf_amd64_{i}").mkdir(parents=True)
        (root / f"silabser.inf_amd64_{i}" / "silabser.inf").write_text(f"[Version]\nDriverVer = 04/13/2023,{v}\n", enc)
    monkeypatch.setattr(u, "system", lambda n: str(tmp_path / n))
    assert u.installed(u.DRIVERS["cp210x"]) == "11.3.0.176" and u.installed(u.DRIVERS["ftdi"]) == ""


class Reply:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def read(self, n):
        a, self.data = self.data[:n], self.data[n:]
        return a


def test_changed_download_is_refused(monkeypatch, tmp_path):
    d = u.DRIVERS["ftdi"]
    monkeypatch.setattr(u, "program_dir", lambda: tmp_path / "p")
    monkeypatch.setattr(u.urllib.request, "urlopen", lambda *a, **k: Reply(b"x" * d.size))
    monkeypatch.setattr(u.subprocess, "run", lambda *a, **k: pytest.fail("nie wolno rozpakować obcego pliku"))
    with pytest.raises(u.DriverError):
        u.fetch(d)

    def offline(*a, **k):
        raise OSError("brak sieci")
    monkeypatch.setattr(u.urllib.request, "urlopen", offline)
    with pytest.raises(u.DriverError, match="brak sieci"):
        u.fetch(d)
    assert u.local(d) is None


def test_download_is_kept_next_to_program(monkeypatch, tmp_path):
    from pathlib import Path
    d = replace(u.DRIVERS["cp210x"], sha=hashlib.sha256(b"cab").hexdigest(), size=3,
                files=(("a.inf", hashlib.sha256(b"inf").hexdigest()),))
    monkeypatch.setattr(u, "program_dir", lambda: tmp_path / "p")
    monkeypatch.setattr(u.urllib.request, "urlopen", lambda *a, **k: Reply(b"cab"))
    monkeypatch.setattr(u.subprocess, "run", lambda a, **k: (Path(a[-1]) / "a.inf").write_bytes(b"inf"))
    seen = []
    assert u.fetch(d, lambda *a: seen.append(a)) == tmp_path / "p" / "sterowniki" / "cp210x" == u.local(d)
    assert seen[-1] == (3, 3)


def test_printer_for_gcc(monkeypatch, safe):
    from laserpilot.gcc import port
    have = [("GCC LaserPro Spirit", "HP", "USB001")]
    monkeypatch.setattr(port, "list_printers", lambda: have)

    def run(exe, args, hwnd=0):
        safe.append((exe, args))
        have.append(("GCC LaserPro Spirit 2", u.GENERIC, "LPT1:"))
        return 0
    monkeypatch.setattr(u, "run_admin", run)
    assert u.add_printer("LPT1") == "GCC LaserPro Spirit 2"
    assert "-PortName 'LPT1:'" in safe[0][1] and "Generic / Text Only" in safe[0][1]
    for bad in ("", "COM3", "USB1'; exit", "USB001:"):
        with pytest.raises(u.DriverError):
            u.add_printer(bad)
    assert len(safe) == 1


# ---------------------------------------------------------------- okno
@pytest.fixture
def dialog(qapp, monkeypatch):
    from laserpilot.ui import dialogs, drivers, main as m
    asked = []
    monkeypatch.setattr(drivers, "ask", lambda w, t, text, *a: asked.append(text) or True)
    monkeypatch.setattr(u, "usb_devices", lambda: [])
    monkeypatch.setattr(u, "installed", lambda d: "")
    monkeypatch.setattr(u, "printer_ports", lambda: [("USB001", "HP LaserJet"), ("USB002", "")])
    st = Settings()
    st.devices = [Device(), new_device("grbl"), new_device("m2"), new_device("gcc")]
    st.current = 0
    w = m.MainWindow(st)
    q = dialogs.DeviceDialog(w, True)
    q.asked = asked
    q.show()
    yield q
    q.drv.busy = False
    q.reject()
    w.machine.shutdown()
    w.canvas.doc.dirty = False
    w.close()


def finish(qapp, tab):
    end = time.monotonic() + 5
    while tab.busy and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.005)
    assert not tab.busy


def test_tab_shows_only_needed_drivers(dialog):
    q = dialog
    assert q.tabs.currentWidget() is q.drv
    for i, kind in enumerate(("ruida", "grbl", "m2", "gcc")):
        q.l.setCurrentRow(i)
        assert {k for k, b in q.drv.box.items() if not b.isHidden()} == set(u.FOR[kind])
        assert q.drv.pbox.isHidden() == (kind != "gcc")
    assert "HP LaserJet" in q.drv.port.itemText(0) and q.drv.port.itemText(1) == "USB002"


def test_install_from_window(dialog, qapp, monkeypatch):
    q, seen = dialog, []

    def install(d, hwnd, step):
        step(1, 2)
        seen.append((d.id, q.drv.busy))
        time.sleep(0.05)
        return "Gotowe."
    monkeypatch.setattr(u, "install", install)
    q.l.setCurrentRow(2)
    q.drv.go["ch341par"].click()
    q.reject()                                           # w trakcie instalacji okna nie da się zamknąć
    q.accept()
    assert q.isVisible() and not q.drv.go["ch341par"].isEnabled()
    q.l.setCurrentRow(3)                                 # zmiana urządzenia w trakcie nie psuje wyniku
    finish(qapp, q.drv)
    assert seen == [("ch341par", True)] and q.drv.msg.text() == "Gotowe." and q.drv.padd.isEnabled()

    def refused(*a):
        raise u.Cancelled("Anulowano.")
    monkeypatch.setattr(u, "install", refused)
    q.l.setCurrentRow(0)
    q.drv.go["ftdi"].click()
    finish(qapp, q.drv)
    assert q.drv.msg.text() == "Anulowano." and "licencj" in q.asked[-1].lower() and "Microsoft" in q.asked[-1]


def test_warns_before_replacing_whisperer_driver(dialog, qapp, monkeypatch):
    q, d = dialog, u.DRIVERS["ch341par"]
    monkeypatch.setattr(u, "usb_devices", lambda: [(ids(d), "libusb0", 0)])
    monkeypatch.setattr(u, "install", lambda *a: "ok")
    q.l.setCurrentRow(2)
    assert "Niczego nie instaluj" in q.drv.state["ch341par"].text()
    q.drv.go["ch341par"].click()
    finish(qapp, q.drv)
    assert "K40 Whisperer przestanie" in q.asked[-1]


def test_new_printer_is_selected(dialog, qapp, monkeypatch):
    q = dialog
    monkeypatch.setattr(u, "add_printer", lambda port, hwnd: f"GCC {port}")
    q.l.setCurrentRow(3)
    q.drv.port.set("USB002")
    q.drv.padd.click()
    finish(qapp, q.drv)
    q.accept()
    assert q.devs[3].printer == "GCC USB002" and q.devs[3].link == "printer"


def test_missing_laser_points_to_driver(monkeypatch):
    from laserpilot.core.job import LinkError
    from laserpilot.grbl import link
    from serial.tools import list_ports
    monkeypatch.setattr(list_ports, "comports", lambda: [])
    with pytest.raises(LinkError, match="Zainstaluj sterownik lasera"):
        link.find_port()
