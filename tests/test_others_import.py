"""Import ustawień z RDWorks i K40 Whisperer. Pliki są zbudowane w teście, wartości jak w tych programach."""
import struct

import pytest

from laserpilot.core.devices import Device, Settings
from laserpilot.core.model import Document
from laserpilot.formats import lightburn as lb
from laserpilot.formats import others

WHISPERER = """( K40 Whisperer Settings File )
( by Scorch - 2023 )
(k40_whisperer_set include_Reng  1 )
(k40_whisperer_set halftone      1 )
(k40_whisperer_set HomeUR        1 )
(k40_whisperer_set show_power    0 )
(k40_whisperer_set negate        0 )
(k40_whisperer_set engraveUP     1 )
(k40_whisperer_set max_power     30 )
(k40_whisperer_set board_name    LASER-M2 )
(k40_whisperer_set units         mm )
(k40_whisperer_set Reng_feed     120 )
(k40_whisperer_set Veng_feed     25 )
(k40_whisperer_set Vcut_feed     8.5 )
(k40_whisperer_set jog_step      5.0 )
(k40_whisperer_set Reng_passes   1 )
(k40_whisperer_set Veng_passes   2 )
(k40_whisperer_set Vcut_passes   3 )
(k40_whisperer_set rast_step     0.004 )
(k40_whisperer_set LaserXsize    325 )
(k40_whisperer_set LaserYsize    220 )
(k40_whisperer_set LaserXscale   1.005 )
(k40_whisperer_set LaserYscale   1.000 )
(k40_whisperer_set designfile    \\042C:/Users/x/a (1).svg\\042 )
"""


def by_name(items):
    return {i.data["desc"]: i for i in items if i.kind == "material"}


def test_whisperer_metric():
    it = lb.read_bytes(WHISPERER.encode(), "k40_whisperer.txt")
    m = by_name(it)
    cut, line, fill, img = (m[k].data["cuts"][0] for k in ("Cięcie", "Grawerowanie po linii", "Grawerowanie",
                                                           "Grawerowanie obrazów"))
    assert (cut.mode, cut.speed, cut.passes) == ("line", 8.5, 3) and (line.speed, line.passes) == (25, 2)
    assert (fill.mode, fill.speed, fill.interval) == ("fill", 120, 0.1016) and (img.mode, img.dither) == ("image", "jarvis")
    assert "moc" in m["Cięcie"].notes[0] and any("od dołu" in x for x in m["Grawerowanie"].notes)
    d = next(i.data for i in it if i.kind == "device")
    assert (d.kind, d.board, d.width, d.height, d.origin_right, d.m2_power, d.m2_scale_x) == ("m2", "M2", 325, 220, True, "knob", 1.005)
    assert next(i.data for i in it if i.kind == "setting") == ("step", 5)


def test_whisperer_inches_and_m3_power():
    t = (WHISPERER.replace("units         mm", "units         in").replace("LASER-M2", "6C6879-LASER-M3")
         .replace("Vcut_feed     8.5", "Vcut_feed     20").replace("LaserXsize    325", "LaserXsize    12.8")
         .replace("show_power    0", "show_power    1") + "(k40_whisperer_set Vcut_power    0.75 )\n")
    it = lb.read_bytes(t.encode(), "a.txt")
    c = by_name(it)["Cięcie"]
    assert c.data["cuts"][0].speed == pytest.approx(20 * 25.4 / 60, abs=1e-3) and c.data["cuts"][0].max_power == 22.5
    assert not c.notes and by_name(it)["Grawerowanie"].data["cuts"][0].interval == 0.1016       # zawsze w calach
    d = next(i.data for i in it if i.kind == "device")
    assert (d.board, d.m2_power, d.width) == ("M3", "pwm", 325.1)


def test_whisperer_broken_values():
    t = WHISPERER.replace("Vcut_feed     8.5", "Vcut_feed     x").replace("LASER-M2", "INNA").replace("1.005", "nan")
    it = lb.read_bytes(t.encode(), "a.txt")
    d = next(i for i in it if i.kind == "device")
    assert d.data.board == "M2" and "INNA" in d.notes[0] and d.data.m2_scale_x == 1
    assert by_name(it)["Cięcie"].data["cuts"][0].speed == 10


LIB = """[Sklejka 3mm]

[Sklejka 3mm]
Note=
COM_Type=Vector
COM_Output=Yes
COM_Speed=18.000000
COM_SpeedDefault=No
COM_Pmin1=55.000000
COM_Pmax1=65.000000
COM_Pmin2=30.000000
COM_Pmax2=30.000000
COM_PowerDefault=No
COM_Blow=Yes
COM_EnLaser1=Yes
COM_EnLaser2=No
COM_EnLaser3=Yes
COM_EnZ=No
COM_WorkType=Cut
Cut_Close=0.300000
Cut_OnDelay=50.000000
Cut_OffDelay=0.000000
Cut_EnSew=Yes
Cut_SewWidth=0.150000

[Pieczątka "A" = 100%]
Note=guma
COM_Type=Vector
COM_Speed=200.000000
COM_Pmin1=12.000000
COM_Pmax1=80.000000
COM_Blow=No
COM_EnLaser1=Yes
COM_WorkType=Scan
COM_EnZ=Yes
COM_ZDownPos=2.000000
Eng_EnSlope=Yes
Eng_SlopeLen=0.400000
Eng_Type=0
Eng_Space=0.050000
Eng_EnCut=Yes
EngCut_Speed=9.000000
EngCut_Pmin1=60.000000
EngCut_Pmax1=70.000000
EngCut_Blow=Yes
EngCut_Close=0.200000

[Foto]
COM_Type=Bmp
COM_Speed=300,5
COM_SpeedDefault=Yes
COM_Pmin1=10
COM_Pmax1=22
COM_WorkType=Scan
Eng_Type=3
Eng_Space=0.127000
Eng_Invert=Yes
"""


@pytest.mark.parametrize("enc", ["cp1250", "utf-8", "utf-8-sig", "utf-16"])
def test_rdworks_library(enc):
    it = lb.read_bytes(LIB.replace("\n", "\r\n").encode(enc), "Param.lib")
    assert [i.data["material"] for i in it] == ["Sklejka 3mm", 'Pieczątka "A" = 100%', "Foto"]
    a, b, c = (i.data["cuts"] for i in it)
    q = a[0]
    assert (q.mode, q.speed, q.min_power, q.max_power, q.air, q.overcut, q.on_delay, q.laser2, q.laser3) == (
        "line", 18, 55, 65, True, 0.3, 50, False, False)
    assert "0.15 mm" in it[0].notes[0]
    assert (b[0].mode, b[0].ramp, b[0].bidir, b[0].interval, b[0].air) == ("fill", 0.4, False, 0.05, False)
    assert (b[1].mode, b[1].speed, b[1].min_power, b[1].max_power, b[1].overcut) == ("line", 9, 60, 70, 0.2)
    assert it[1].data["desc"] == "Grawerowanie i cięcie: guma" and "przed 2 mm" in it[1].notes[0]
    assert (c[0].mode, c[0].speed, c[0].angle, c[0].bidir, c[0].negative) == ("image", 300.5, 90, True, True)
    assert "domyślną" in it[2].notes[0]


def record(col, **kw):
    r = bytearray(619)
    r[0:3] = bytes.fromhex(col)
    r[4] = 1
    for k, off in (("speed", 8), ("pmin", 0x10), ("pmax", 0x18), ("gap", 0x135), ("seal", 0x18D), ("on", 0x19D)):
        struct.pack_into("<d", r, off, kw.get(k, 0.0))
    r[0x30], r[0x64], r[0x124], r[0x134] = (kw.get(k, 0) for k in ("air", "two", "mode", "swing"))
    return bytes(r)


def old_rld(used, bitmap=None, font=8, shape=6):
    """Projekt RDWorks 8.01.24 z podanymi warstwami w użyciu."""
    s = font - 8 + shape - 6
    d = bytearray(0x449C3 + s)
    d[:16] = others.RLD + b"8.0.01"
    d[0xFE], d[0x12A], d[0x12B + font] = 1, font, shape
    for k, c in enumerate(("000000", "0000ff", "ff0000", "00ff00")):
        d[0x191 + s + 619 * k:0x194 + s + 619 * k] = bytes.fromhex(c)
    d += struct.pack("<I", len(used) + bool(bitmap))
    for r in used:
        d += b"\0\0\0\0" + r[:617]
    if bitmap:
        d += b"\1\0\1\0" + bitmap[:475]
    return bytes(d)


@pytest.mark.parametrize("font", [8, 12])
def test_rdworks_project(font):
    d = old_rld([record("ff0000", speed=22, pmin=40, pmax=60, air=1, mode=1, seal=0.5, on=30),
                 record("0000ff", speed=250, pmin=10, pmax=18, mode=0, swing=1, gap=0.08, two=1)],
                record("000000", speed=400, pmin=8, pmax=10), font=font)
    it = lb.read_bytes(d, "tabliczka.rld")
    a, b, c = (i.data["cuts"][0] for i in it)
    assert (a.mode, a.speed, a.min_power, a.max_power, a.air, a.overcut, a.on_delay) == ("line", 22, 40, 60, True, 0.5, 30)
    assert (b.mode, b.speed, b.interval, b.bidir, b.laser2) == ("fill", 250, 0.08, True, True)
    assert (c.mode, c.speed, c.max_power) == ("image", 400, 10)
    assert [i.data["desc"] for i in it][:2] == ["Cięcie (warstwa 1, czerwona)", "Grawerowanie (warstwa 2, niebieska)"]
    assert it[0].data["material"] == "tabliczka"


def new_rld(vector, bitmap, objects):
    """Nowszy układ: tabele wszystkich warstw, a użyte kolory widać dopiero w obiektach."""
    a = 1236
    b = a + 256 * 1151 + 26
    d = bytearray(b + 256 * 1009 + 64)
    d[:16] = others.RLD + b"8.0.01"
    pal = lambda k: bytes.fromhex(("0000ff", "ff0000", "00ff00")[k]) if k < 3 else bytes((k, 255 - k, 9))
    for k in range(-1, 256):
        q = a + 1151 * k
        d[q + 327:q + 330] = b"\0\0\0" if k < 0 else pal(k)
        v = vector.get(k, {})
        struct.pack_into("<3d", d, q + 335, v.get("speed", 100), v.get("pmin", 20), v.get("pmax", 30))
        d[q + 375], d[q + 619], d[q + 1151] = v.get("air", 0), v.get("passes", 1) > 1, v.get("mode", 1)
        struct.pack_into("<i", d, q + 623, v.get("passes", 1))
        struct.pack_into("<d", d, q + 1168, v.get("gap", 0.1))
    for k in range(256):
        q = b + 1009 * k
        v = bitmap.get(k, {})
        d[q + 159:q + 162] = pal(k)
        struct.pack_into("<3d", d, q + 167, v.get("speed", 100), v.get("pmin", 20), v.get("pmax", 30))
        struct.pack_into("<d", d, q + 1010, v.get("gap", 0.1))
    for n, (bmp, k) in enumerate(objects, 1):
        d += struct.pack("<HHBI", 1 + bmp, 1 + bmp, 0, n) + (b"\0\0\0" if k < 0 else pal(k)) + b"\0"
        d += struct.pack("<4d", 1, 50, 2, 40) + bytes(90)
    return bytes(d)


def test_rdworks_newer_project():
    d = new_rld({-1: {"speed": 15, "pmax": 77, "passes": 3, "air": 1}, 1: {"speed": 180, "mode": 0, "gap": 0.07}},
                {2: {"speed": 333, "pmax": 21, "gap": 0.12}}, [(0, -1), (0, 1), (0, -1), (1, 2)])
    a, b, c = (i.data["cuts"][0] for i in lb.read_bytes(d, "n.rld"))
    assert (a.mode, a.speed, a.max_power, a.passes, a.air) == ("line", 15, 77, 3, True)
    assert (b.mode, b.speed, b.interval) == ("fill", 180, 0.07)
    assert (c.mode, c.speed, c.max_power, c.interval) == ("image", 333, 21, 0.12)


def test_unknown_project_is_refused():
    good = old_rld([record("ff0000", speed=22, pmax=60, mode=1)])
    for d in (others.RLD + b"9.9.99" + bytes(5000), good[:-300], good.replace(struct.pack("<d", 60), struct.pack("<d", 6e9)),
              old_rld([]), new_rld({}, {}, [])):
        with pytest.raises(ValueError):
            lb.read_bytes(d, "x.rld")
    with pytest.raises(ValueError, match="nie jest plik ustawień"):
        lb.read_bytes(b"zwykly tekst\n", "a.txt")


def test_find_local(tmp_path, monkeypatch):
    for v in ("ProgramFiles", "ProgramFiles(x86)"):
        monkeypatch.setenv(v, str(tmp_path / v))
    p = tmp_path / "ProgramFiles" / "RDWorksV8" / "Param.lib"
    p.parent.mkdir(parents=True)
    p.write_text(LIB, encoding="utf-8")
    monkeypatch.setattr(others.Path, "home", lambda: tmp_path)
    (tmp_path / "k40_whisperer.txt").write_text(WHISPERER)
    assert {tmp_path / "k40_whisperer.txt", p} <= set(others.find_local())


# ------------------------------------------------------------ okno importu
@pytest.fixture
def win(qapp, monkeypatch, tmp_path):
    from laserpilot.ui import control, lbimport, main
    monkeypatch.setenv("LASERPILOT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(others, "_places", lambda: [])
    msgs = []
    for mod in (main, control, lbimport):
        monkeypatch.setattr(mod, "warn", lambda parent, text, *a: msgs.append(text))
    s = Settings()
    s.devices, s.current = [Device(name="Duzy", link="sim")], 0
    w = main.MainWindow(s)
    w.msgs = msgs
    yield w
    w.canvas.doc.dirty = False
    w.close()
    Document.defaults, Document.default_opt = {}, {}
    qapp.processEvents()


def test_window_imports_both(win, tmp_path):
    from laserpilot.ui.lbimport import LightBurnImport
    k, p = tmp_path / "k40_whisperer.txt", tmp_path / "Param.lib"
    k.write_text(WHISPERER)
    p.write_text(LIB, encoding="cp1250")
    d = LightBurnImport(win, [k, p])
    d.suffix.setText("K40")
    d.run()
    lib = {(x["material"], x["desc"]) for x in win.materials.items}
    assert ("K40 Whisperer (K40)", "Cięcie") in lib and ("Sklejka 3mm (K40)", "Cięcie") in lib and not win.msgs
    m2 = win.settings.devices[-1]
    assert (m2.kind, m2.origin_right, m2.m2_scale_x) == ("m2", True, 1.005) and win.move_panel.dist.value() == 5
    n = len(win.settings.devices)
    k.write_text(WHISPERER.replace("1.005", "1.010").replace("LASER-M2", "LASER-B1"))
    d = LightBurnImport(win, [k])                       # drugi raz: ta sama maszyna jest poprawiana, a nie dodawana
    d.run()
    assert len(win.settings.devices) == n and (win.settings.devices[-1].board, win.settings.devices[-1].m2_scale_x) == ("B1", 1.01)


def test_dropped_files_open_the_window(win, tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(win, "lightburn_import", got.append)
    k, t = tmp_path / "ustawienia.txt", tmp_path / "notatka.txt"
    k.write_text(WHISPERER)
    t.write_text("nic")
    win.drop_files([str(k), str(tmp_path / "PARAM.LIB"), str(tmp_path / "a.rld")])
    assert got == [[str(k), str(tmp_path / "PARAM.LIB"), str(tmp_path / "a.rld")]]
    win.drop_files([str(t)])
    assert len(got) == 1 and win.msgs
