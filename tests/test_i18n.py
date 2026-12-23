"""Pliki tłumaczeń: szablon zgodny z kodem, komplet angielskiego, nowe języki."""
import os
import re
import subprocess
import sys

import pytest

from laserpilot import i18n


@pytest.fixture(autouse=True)
def polish_after():
    yield
    i18n.load("pl")


def test_template_matches_code_and_english_is_complete():
    texts = i18n.extract()
    assert set(i18n.read_po(i18n.DIR / "laserpilot.pot")) - {""} == set(texts), "uruchom: python -m laserpilot.i18n"
    en = i18n.read_po(i18n.DIR / "en.po")
    assert not [t for t in texts if not en.get(t)]
    for t in texts:
        assert i18n.usable(t, en[t]) and ("{" not in t or i18n.fields(t) == i18n.fields(en[t])), t
        assert not re.search("[ąćęłńóśźż]", en[t]), en[t]


def test_new_language_file(tmp_path, monkeypatch):
    monkeypatch.setenv("LASERPILOT_HOME", str(tmp_path))
    p = i18n.new_file("de", "Deutsch")
    s = p.read_text(encoding="utf-8")
    assert "#. EN: Save as..." in s and "X-Language-Name: Deutsch" in s
    s = s.replace('msgid "Zapisz"\nmsgstr ""', 'msgid "Zapisz"\nmsgstr "Speichern"')
    s = s.replace('msgid "Zapisano {fn}"\nmsgstr ""', 'msgid "Zapisano {fn}"\nmsgstr "Gespeichert {zle}"')
    p.write_text(s, encoding="utf-8-sig")           # tak zapisuje Notatnik
    assert i18n.available()["de"] == "Deutsch"
    assert i18n.load("de") == "de" and i18n.tr("Zapisz") == "Speichern"
    assert i18n.tr("Cofnij") == "Undo"              # brakujące - po angielsku
    assert i18n.tr("Zapisano {fn}", fn="x") == "Saved x"    # błędne pole nie psuje programu
    # ponowne utworzenie niczego nie kasuje
    i18n.new_file("de", "Deutsch")
    assert i18n.read_po(p)["Zapisz"] == "Speichern"
    for bad in ("", "pl", "../x", "DE", "niemiecki"):
        with pytest.raises(ValueError):
            i18n.new_file(bad, "x")
    monkeypatch.setattr(i18n, "_system", lambda: "fr_FR")
    assert i18n.choose("auto") == "en"
    monkeypatch.setattr(i18n, "_system", lambda: "de_AT")
    assert i18n.choose("auto") == "de" and i18n.choose("xx") == "pl"


CODE = """
import re, sys
from PySide6.QtWidgets import QApplication, QWidget, QLabel, QAbstractButton, QGroupBox, QTabWidget, QComboBox
app = QApplication([])
from laserpilot.core.devices import Settings
from laserpilot.ui.main import MainWindow
from laserpilot.ui.about import AboutDialog
from laserpilot.ui.vision import VisionDialog
from laserpilot.ui import dialogs
w = MainWindow(Settings()); w.resize(1400, 900)
d = [w, AboutDialog(w), VisionDialog(w)]
bad = set()
def look(t):
    if re.search('[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]', t or ''): bad.add(t)
for a in w.acts.values(): look(a.text()); look(a.toolTip())
for x in d:
    for c in x.findChildren(QWidget) + [x]:
        look(c.windowTitle()); look(c.toolTip())
        if isinstance(c, (QLabel, QAbstractButton)): look(c.text())
        if isinstance(c, QGroupBox): look(c.title())
        if isinstance(c, QTabWidget): [look(c.tabText(i)) for i in range(c.count())]
        if isinstance(c, QComboBox): [look(c.itemText(i)) for i in range(c.count())]
print('ZLE', sorted(bad)); print('TYT', w.acts['save'].text(), '|', d[2].windowTitle())
import os; sys.stdout.flush(); os._exit(0)
"""


def test_english_interface(tmp_path):
    env = {**os.environ, "LASERPILOT_LANG": "en", "LASERPILOT_HOME": str(tmp_path), "QT_QPA_PLATFORM": "offscreen",
           "PYTHONIOENCODING": "utf-8"}
    r = subprocess.run([sys.executable, "-c", CODE], env=env, cwd=i18n.ROOT, capture_output=True, text=True,
                       encoding="utf-8", timeout=90)
    assert "ZLE []" in r.stdout and "TYT Save | Print marks and head camera" in r.stdout, r.stdout + r.stderr[-2000:]
