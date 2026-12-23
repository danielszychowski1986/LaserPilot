"""Import ustawień z LightBurna: odczyt plików i okno importu."""
import json
import zipfile

import numpy as np
import pytest

from laserpilot.core import geometry as g
from laserpilot.core.devices import Device, Settings, from_lightburn
from laserpilot.core.model import Cut, Document, Layer, Shape
from laserpilot.core.planner import build_plan
from laserpilot.formats import import_file
from laserpilot.formats import lightburn as lb

CLB = '''<?xml version="1.0" encoding="UTF-8"?><LightBurnLibrary DisplayName="moja">
<Material name="Sklejka">
 <Entry Thickness="3.0000" Desc="Ciecie"><CutSetting type="Cut"><index Value="0"/><maxPower Value="65"/>
  <maxPower2 Value="20"/><speed Value="18"/></CutSetting></Entry>
 <Entry Thickness="-1.0000" NoThickTitle="Grawer" Desc="Logo"><CutSetting type="Scan"><index Value="0"/>
  <minPower Value="12"/><maxPower Value="22"/><speed Value="350"/><interval Value="0.08"/><runBlower Value="0"/>
  <zOffset Value="-1.5"/><SubLayer type="Cut" index="1"><speed Value="15"/><maxPower Value="70"/><minPower Value="70"/>
  </SubLayer></CutSetting></Entry></Material></LightBurnLibrary>'''


def cut(typ="Cut", **kw):
    c, lost = lb._cut(lb._P(kw), typ)
    return c, lost


def test_defaults_are_lightburns():
    """Pominięte pole ma wartość domyślną LightBurna, a nie naszą."""
    c, lost = cut()
    assert (c.mode, c.speed, c.max_power, c.min_power, c.passes, c.air, c.laser1, c.laser2) == \
        ("line", 100, 20, 20, 1, True, True, False)
    assert not (c.perf or c.tabs or c.tab_spacing or c.lead_in or c.on_delay or c.kerf) and not lost
    c, _ = cut("Scan")
    assert (c.mode, c.interval, c.bidir, c.crosshatch, c.fill_group, c.halftone_lpi) == \
        ("fill", 0.1, True, False, "all", 50)


def test_every_cut_field():
    c, lost = cut(speed="12", maxPower="70", minPower="40", numPasses="3", runBlower="0", kerf="0.12", overcut="0.5",
                  perforate="1", perfLen="4", perfSkip="0.7", leadIn="1", doLeadOut="1", leadLength="2.5",
                  enableCutThroughStart="1", startDelay="150", enableCutThroughEnd="0", endDelay="90",
                  tabsEnabled="1", manualTabs="0", tabsUseSpacing="0", tabCount="4", tabSize="0.8", suboutput="0",
                  enableLaser2="1", maxPower2="33")
    assert (c.speed, c.max_power, c.min_power, c.passes, c.air, c.kerf, c.overcut) == (12, 70, 40, 3, False, .12, .5)
    assert (c.perf, c.perf_on, c.perf_off, c.lead_in, c.lead_out) == (True, 4, .7, 2.5, 2.5)
    assert (c.on_delay, c.off_delay) == (150, 0)                      # wyłączonego opóźnienia nie bierzemy
    assert (c.tabs, c.tab_size, c.tab_spacing, c.output, c.laser2, c.max_power2) == (4, .8, 0, False, True, 33)
    assert len(lost) == 1 and "45" in lost[0]
    c, _ = cut(tabsEnabled=True, manualTabs=False, tabSpacing=80)      # zapis JSON: liczby i wartości logiczne
    assert (c.tabs, c.tab_spacing) == (0, 80)
    assert cut(perfLen="0.1", perfSkip="0.1")[0].perf is False         # długość bez włączonej perforacji
    assert cut(minPower="10", maxPower="60", forceConstantPower="1")[0].min_power == 60
    c, _ = cut("Scan", angle="45", anglePerPass="15", crossHatch="1", bidir="0", scanOpt="individual")
    assert (c.angle, c.angle_inc, c.crosshatch, c.bidir, c.fill_group) == (45, 15, True, False, "shape")
    c, _ = cut("Image", ditherMode="halftone", negative="1", cellsPerInch="60", halftoneAngle="30", dpi="318")
    assert (c.mode, c.dither, c.negative, c.halftone_lpi, c.halftone_angle) == ("image", "halftone", True, 60, 30)
    assert c.interval == pytest.approx(25.4 / 318, abs=1e-5)


@pytest.mark.parametrize("kw,word", [
    ({"zOffset": 2}, "osi Z"), ({"zPerPass": 1}, "osi Z"), ({"dotMode": 1}, "punktowy"), ({"rampLength": 3}, "rampa"),
    ({"tabsEnabled": 1}, "ręcznie"), ({"overrideFrequency": 1, "frequency": 5000}, "5000"),
    ({"defaultPower1": 1}, "domyślną"), ({"enableCutThrough": 1, "throughPower": 30}, "przebijania")])
def test_reports_what_is_lost(kw, word):
    assert word in " ".join(cut(**kw)[1])


def test_z_axis_settings_are_imported():
    c, lost = cut(zOffset="-1.5", zPerPass="3", numPasses="2")
    assert (c.z_offset, c.z_step, c.passes) == (-1.5, 3, 2) and "kierunek osi Z" in " ".join(lost)
    c, lost = cut()
    assert (c.z_offset, c.z_step) == (0, 0) and "osi Z" not in " ".join(lost)


def test_bad_values_do_not_break():
    c, _ = cut("Cos", speed="nan", maxPower="250", minPower="-4", numPasses="x", interval="0")
    assert (c.mode, c.speed, c.max_power, c.min_power, c.passes, c.interval) == ("line", 100, 100, 0, 1, 0.1)


def test_library(tmp_path):
    f = tmp_path / "a.clb"
    f.write_text(CLB, encoding="utf-8")
    a, b = lb.read(f)
    assert (a.data["material"], a.data["thickness"], a.data["desc"]) == ("Sklejka", 3, "Ciecie")
    assert (a.data["cuts"][0].speed, a.data["cuts"][0].max_power, a.notes) == (18, 65, [])
    assert (b.data["thickness"], b.data["desc"]) == (0, "Grawer: Logo")
    x, y = b.data["cuts"]
    assert (x.mode, x.speed, x.interval, x.air, y.mode, y.speed, y.max_power) == ("fill", 350, .08, False, "line", 15, 70)
    assert "osi Z" in b.notes[0]


def prefs(**dev):
    lay = {"PPI": 200, "ditherMode": "stucki", "index": 0, "interval": 0.10000000149011612, "maxPower": 20,
           "minPower": 20, "name": "C00", "speed": 100, "type": "Cut", "runBlower": True}
    return {"CutList": [lay, {**lay, "index": 1, "name": "C01", "speed": 25, "maxPower": 60},
                        {**lay, "index": 2, "name": "Foto", "type": "Image"}],
            "DeviceList": [{"DisplayName": "Duzy", "Name": "Ruida", "Width": 1300, "Height": 900, "MirrorX": False,
                            "MirrorY": True, "Type": "Serial", "DefaultCutList": [], **dev},
                           {"DisplayName": "Dioda", "Name": "GRBL", "Width": 400, "Height": 380, "MirrorX": False},
                           {"DisplayName": "Stary", "Name": "Smoothieware", "Width": 400, "Height": 400}],
            "GridSpacing": 20, "GridSnap": 1, "MoveJogSpeed": 80, "DefaultFontName": "Arial",
            "Optimize_RemoveOverlaps": True, "Optimize_ByPriority": -1, "Optimize_InnerToOuter": True}


def test_preferences(tmp_path):
    f = tmp_path / "prefs.ini"
    f.write_text(json.dumps(prefs()), encoding="utf-8")
    it = lb.read(f)
    lay = [i.data.layer for i in it if i.kind == "layer"]
    assert [(q.index, q.name) for q in lay] == [(1, ""), (2, "Foto")]     # warstwa fabryczna pominięta
    assert (lay[0].cuts[0].speed, lay[0].cuts[0].max_power) == (25, 60)
    a, b, c = [i for i in it if i.kind == "device"]
    assert (a.data.name, a.data.width, a.data.height, a.data.origin_right, a.data.kind) == ("Duzy", 1300, 900, False, "ruida")
    assert (b.data.kind, b.data.height, b.data.origin_front) == ("grbl", 380, True)
    assert c.data.kind == "" and "Smoothieware" in c.notes[0]
    s = dict(i.data for i in it if i.kind == "setting")
    assert (s["grid"], s["jog"], s["optimize"]["remove_overlaps"], s["optimize"]["by_priority"]) == (20, 80, True, False)


def test_scan_offset_is_doubled():
    """LightBurn przesuwa każdą linię o wpisaną wartość, nasza tabela zawiera całą zmierzoną odległość."""
    d = prefs(ReverseIntervalCompensation=True, ScanOffsets=[{"Speed": 300, "Offset": 0.1}, {"Speed": 100, "Offset": 0.03}])
    dev, notes = from_lightburn(d["DeviceList"][0])
    assert dev.scan_offsets == [[100, 0.06], [300, 0.2]] and dev.scan_offset(300) / 2 == pytest.approx(0.1)
    assert "korekta skanu" in notes[0]
    d["DeviceList"][0]["ReverseIntervalCompensation"] = False
    assert from_lightburn(d["DeviceList"][0])[0].scan_offsets == []
    dev, _ = from_lightburn({"Name": "Ruida", "Type": "UDP", "Settings": {"Address": "192.168.0.77"}})
    assert (dev.link, dev.host) == ("udp", "192.168.0.77")


def test_params_only_certain_units(tmp_path):
    f = tmp_path / "a.lbset"
    f.write_text(json.dumps({"Name": "Ruida", "Settings": [
        {"Desc": "Max speed", "ID": "0x23", "Value": 500}, {"Desc": "Min power", "ID": "0x12", "Value": 12},
        {"Desc": "Z dock", "ID": "0x22d", "Value": -231145.472}, {"Desc": "Homing", "ID": "0x200008", "Value": True},
        {"Desc": "Step", "ID": "0x21", "Value": 11.254518}]}), encoding="utf-8")
    it, = lb.read(f)
    assert it.data["values"] == {0x23: 500, 0x12: 12}
    assert [n for n, _ in it.data["other"]] == ["Homing", "Step"]


def test_bundle_and_bad_files(tmp_path):
    f = tmp_path / "a.lbzip"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("libs/moja.clb", CLB)
        z.writestr("prefs.lbprefs", json.dumps(prefs()))
        z.writestr("hotkeys.txt", "xyz")
    it = lb.read(f)
    assert sum(i.kind == "material" for i in it) == 2 and sum(i.kind == "device" for i in it) == 3
    assert "hotkeys.txt" in it[-1].data
    for name, b in (("a.clb", b"<LightBurnLibrary><Mat"), ("b.clb", b"<svg/>"), ("c.lbdev", b"{zle"), ("d.lbzip", b"PK\3\4zz"),
                    ("e.lbprefs", b"[General]\nx=1"), ("f.clb", b""), ("g.lbdev", b"{}")):
        p = tmp_path / name
        p.write_bytes(b)
        with pytest.raises(ValueError):
            print(name, lb.read(p))


def test_find_local(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert lb.find_local() == []
    d, libs = tmp_path / "LightBurn", tmp_path / "biblioteki"
    d.mkdir(), libs.mkdir()
    (libs / "a.clb").write_text(CLB, encoding="utf-8")
    (libs / "b.clb").write_text(CLB, encoding="utf-8")
    (d / "prefs.ini").write_text(json.dumps({**prefs(), "LastLibraryPath": str(libs), "Lib": str(libs / "a.clb"),
                                             "Inna": "Z:/nie/ma.clb"}), encoding="utf-8")
    assert [p.name for p in lb.find_local()] == ["prefs.ini", "a.clb", "b.clb"]


def test_project_line_and_image_in_one_colour(tmp_path, qapp):
    import base64

    from PIL import Image

    from laserpilot.core.raster import to_png
    png = base64.b64encode(to_png(Image.new("L", (10, 10), 0))).decode()
    f = tmp_path / "a.lbrn2"
    f.write_text(f'''<LightBurnProject AppVersion="1.0.04" MirrorX="True" MirrorY="True">
    <CutSetting type="Cut"><index Value="0"/><maxPower Value="65"/><speed Value="12"/><zOffset Value="1"/></CutSetting>
    <CutSetting_Img type="Image"><index Value="0"/><maxPower Value="25"/><speed Value="300"/></CutSetting_Img>
    <Shape Type="Rect" CutIndex="0" W="40" H="20" Cr="0"><XForm>1 0 0 1 100 50</XForm></Shape>
    <Shape Type="Bitmap" CutIndex="0" W="10" H="10" Data="{png}"><XForm>1 0 0 1 200 50</XForm></Shape>
    </LightBurnProject>''', encoding="utf-8")
    (rect, pic), layers = import_file(str(f), Device())
    assert layers[rect.layer].cuts[0].speed == 12 and layers[pic.layer].cuts[0].speed == 300
    assert rect.layer != pic.layer and layers[pic.layer].cuts[0].mode == "image"
    assert "osi Z" in layers[0].lost[0] and "lost" not in layers[0].to_dict()


def test_tab_spacing():
    doc = Document()
    doc.shapes.append(Shape.rect(10, 10, 100, 50))
    doc.layer(0).cuts = [Cut(tab_spacing=60, tab_size=1)]              # obwód 300 mm -> 5 mostków
    op, = [o for o in build_plan(doc).ops if o.kind == "vector"]
    assert sum(g.poly_len(np.asarray(q)) for q in op.polys) == pytest.approx(295, abs=.1)


# ------------------------------------------------------------ okno
@pytest.fixture
def win(qapp, monkeypatch, tmp_path):
    from laserpilot.ui import control, lbimport, main
    monkeypatch.setenv("LASERPILOT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    msgs = []
    for mod in (main, control, lbimport):
        monkeypatch.setattr(mod, "warn", lambda parent, text, *a: msgs.append(text))
    s = Settings()
    s.devices, s.current = [Device(name="Duzy", link="sim")], 0
    w = main.MainWindow(s)
    w.msgs = msgs
    w.show()
    yield w
    w.canvas.doc.dirty = False
    w.close()
    Document.defaults, Document.default_opt = {}, {}
    qapp.processEvents()


def rows(d):
    return {n.text(0): n for n in d._leaves()}


def test_window_imports_selected(win, tmp_path, qapp):
    from PySide6.QtCore import Qt

    from laserpilot.ui.lbimport import LightBurnImport
    a, b = tmp_path / "a.clb", tmp_path / "p.lbprefs"
    a.write_text(CLB, encoding="utf-8")
    b.write_text(json.dumps(prefs()), encoding="utf-8")
    win.materials.items = [{"material": "sklejka", "thickness": 3.0, "desc": "Ciecie", "cuts": [Cut(speed=9)]},
                           {"material": "Pleksi", "thickness": 5.0, "desc": "Moje", "cuts": [Cut(speed=5)]}]
    win.materials.save()
    d = LightBurnImport(win, [a, b])
    r = rows(d)
    assert "zastąpi" in r["3 mm  Ciecie"].text(2) and "osi Z" in r["Grawer: Logo"].text(2)
    assert not r["Stary"].flags() & Qt.ItemFlag.ItemIsUserCheckable
    r["C02 Foto"].setCheckState(0, Qt.CheckState.Unchecked)
    d._all(False)
    assert not d.go.isEnabled()
    d._all(True)
    r["C02 Foto"].setCheckState(0, Qt.CheckState.Unchecked)
    d.defaults.setChecked(True)
    assert "(" in d.go.text() and d.go.isEnabled()
    d.run()
    lib = {(x["material"], x["desc"]): x["cuts"] for x in win.materials.items}
    assert len(lib) == 4 and lib["Pleksi", "Moje"][0].speed == 5 and lib["Sklejka", "Ciecie"][0].speed == 18
    assert ("Warstwy z LightBurna", "C02 Foto") not in lib
    assert (win.settings.file.parent / "materialy-przed-importem.json").is_file()
    dev, diode = win.settings.devices
    assert (diode.name, diode.kind, diode.link) == ("Dioda", "grbl", "usb")
    assert (dev.width, dev.height, dev.link, dev.jog_speed) == (1300, 900, "sim", 80)     # połączenie bez zmian
    assert win.settings.ui["grid"] == 20 and win.canvas.grid == 20
    # nowe projekty dostają warstwy i optymalizację z LightBurna
    win.new_doc()
    q = win.canvas.doc
    assert q.layer(1).cuts[0].speed == 25 and q.layer(0).cuts[0] == Cut() and q.optimize["remove_overlaps"]
    q.layer(1).cuts[0].speed = 1
    assert Document.defaults[1].cuts[0].speed == 25                      # projekt nie psuje wzorca
    # drugi raz nie ma czego importować poza odznaczoną warstwą
    assert sum(d._checks().values()) == 0 and "Gotowe" in d.head.text()
    d2 = LightBurnImport(win, [a, b])
    assert [n.text(0) for n in d2._leaves() if n.checkState(0) == Qt.CheckState.Checked] == ["C02 Foto"]
    d2.suffix.setText("Ruida")
    d2._rebuild()
    assert sum(d2._checks().values()) == 4                               # z dopiskiem to osobne wpisy
    # ustawienia przetrwają ponowne uruchomienie
    s = Settings()
    assert s.devices[0].width == 1300 and s.ui["layers"]["1"]["cuts"][0]["speed"] == 25


def test_window_without_lightburn(win, tmp_path):
    from laserpilot.ui.lbimport import LightBurnImport
    d = LightBurnImport(win)
    assert "Na tym komputerze nie ma" in d.head.text() and not d.go.isEnabled()
    f = tmp_path / "x.clb"
    f.write_text("nic", encoding="utf-8")
    d.load([f])
    assert "x.clb" in win.msgs[-1] and not d.items


def test_default_layer_button(win):
    from laserpilot.ui.layers import CutEditor
    e = CutEditor(win, Layer(3, [Cut(speed=77)]), on_default=win.set_default_layer)
    e._default()
    win.new_doc()
    assert win.canvas.doc.layer(3).cuts[0].speed == 77
    e._factory()
    e._default()
    win.new_doc()
    assert win.canvas.doc.layer(3).cuts == [Cut()] and win.settings.ui["layers"] == {}


def test_controller_backup(win, tmp_path, monkeypatch):
    """Kopia .lbset tylko zaznacza różnice, a zaokrąglenie procentów nie jest różnicą."""
    from PySide6.QtWidgets import QFileDialog

    from laserpilot.ui.control import ParamsDialog
    f = tmp_path / "a.lbset"
    f.write_text(json.dumps({"Settings": [{"Desc": "v", "ID": "0x23", "Value": 400}, {"Desc": "a", "ID": "0x25", "Value": 1500},
                                          {"Desc": "p", "ID": "0x12", "Value": 12}, {"Desc": "Krok", "ID": "0x21", "Value": 11.2}]}))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(f), ""))
    d = ParamsDialog(win)
    d.raw = {}
    d.restore()
    assert "Najpierw" in win.msgs[-1]
    d.raw = {0x23: 500_000, 0x25: 1_500_000, 0x12: 1990, 0x21: 5}
    d.restore()
    assert d.edits == {0x23: 400_000} and "nie porównuje: 1" in win.msgs[-1]


def test_drop_library_opens_window(win, tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(win, "lightburn_import", got.append)
    win.drop_files([str(tmp_path / "a.CLB")])
    assert got == [[str(tmp_path / "a.CLB")]]


@pytest.mark.parametrize("how", ["Zamknij", "X", "Esc"])
def test_closing_the_window_does_not_crash(win, tmp_path, qapp, how):
    """0.4.0 wywracało program przy zamykaniu: pole „done” zasłaniało funkcję QDialog.done()."""
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    f = tmp_path / "a.clb"
    f.write_text(CLB, encoding="utf-8")
    seen = []

    def click():
        d = qapp.activeModalWidget()
        b = {x.text(): x for x in d.findChildren(QPushButton)}
        QTest.mouseClick(d.go, Qt.MouseButton.LeftButton)
        seen.append(d.head.text())
        if how == "X":
            d.close()
        elif how == "Esc":
            QTest.keyClick(d, Qt.Key.Key_Escape)
        else:
            QTest.mouseClick(b["Zamknij"], Qt.MouseButton.LeftButton)
    QTimer.singleShot(50, click)
    win.lightburn_import([f])
    assert "Gotowe" in seen[0] and len(win.materials.items) == 2 and qapp.activeModalWidget() is None
