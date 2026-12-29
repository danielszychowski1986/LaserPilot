"""Buduje LaserPilot.exe dla Windows: .venv\\Scripts\\python zbuduj_exe.py

Wynik: dist\\LaserPilot\\LaserPilot.exe oraz dist\\LaserPilot-<wersja>-windows.zip.
Jeśli LaserPilot z tego folderu jest właśnie uruchomiony, wynik trafia do dist\\LaserPilot-<wersja>\\LaserPilot.
Zapisuje tylko w folderze dist. Pliki robocze powstają w folderze tymczasowym i są kasowane, bo leży wśród nich
drugi, niedziałający LaserPilot.exe. Wymaga: pip install -r requirements-dev.txt

Uwaga: nie zmieniaj folderu wyniku na główny. Windows nie odróżnia „LaserPilot” od „laserpilot”,
więc program nadpisałby własne źródła.
"""
import importlib.metadata as md
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from laserpilot import __version__  # noqa: E402

_TMP = tempfile.TemporaryDirectory(prefix="laserpilot_budowa_", ignore_cleanup_errors=True)
BUILD, DIST = Path(_TMP.name), ROOT / "dist"
DRIVERS = ("ch341ser", "ch341par")
DOCS = ("LICENCJA.txt", "LICENCJE-BIBLIOTEK.txt", "ZMIANY.md", "PLANY.md")
LIBS = ("PySide6_Essentials", "shiboken6", "numpy", "opencv-python-headless", "pillow", "shapely", "pypdfium2", "ezdxf",
        "fonttools", "pyparsing", "typing_extensions", "svgelements", "segno", "pyserial", "pyusb", "libusb-package",
        "importlib_resources", "pyinstaller")
# składniki, których program nie używa, a które PyInstaller mógłby dołączyć
SKIP = ("tkinter", "pytest", "matplotlib", "networkx", "onnxruntime", "pymupdf", "fitz", "pymupdf4llm", "IPython",
        "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtOpenGL", "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtDesigner")


def make_icon() -> Path:
    """Plik .ico ze wszystkimi rozmiarami, każdy narysowany osobno z ikona.svg."""
    from PIL import Image
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    app = QGuiApplication.instance() or QGuiApplication([])
    r, pics = QSvgRenderer(str(ROOT / "laserpilot/zasoby/ikona.svg")), []
    for s in (256, 128, 64, 48, 40, 32, 24, 20, 16):
        im = QImage(s, s, QImage.Format.Format_RGBA8888)
        im.fill(Qt.GlobalColor.transparent)
        p = QPainter(im)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r.render(p, QRectF(0, 0, s, s))
        p.end()
        pics.append(Image.frombytes("RGBA", (s, s), bytes(im.constBits()), "raw", "RGBA", im.bytesPerLine()))
    f = BUILD / "ikona.ico"
    pics[0].save(f, sizes=[i.size for i in pics], append_images=pics[1:])
    del app
    return f


def version_file() -> Path:
    n = ", ".join((__version__.split(".") + ["0"])[:4])
    f = BUILD / "wersja.txt"
    f.write_text(f"""VSVersionInfo(ffi=FixedFileInfo(filevers=({n}), prodvers=({n})), kids=[
StringFileInfo([StringTable('041504B0', [StringStruct('FileDescription', 'LaserPilot'),
StringStruct('FileVersion', '{__version__}'), StringStruct('ProductName', 'LaserPilot'),
StringStruct('ProductVersion', '{__version__}'), StringStruct('OriginalFilename', 'LaserPilot.exe'),
StringStruct('LegalCopyright', 'Freeware')])]), VarFileInfo([VarStruct('Translation', [1045, 1200])])])
""", encoding="utf-8")
    return f


def licences(to: Path) -> None:
    """Pełne teksty licencji bibliotek dołączonych do programu."""
    shutil.copytree(ROOT / "licencje", to, dirs_exist_ok=True)             # Qt i pyserial nie mają ich w pakiecie
    for lib in LIBS:
        for f in md.files(lib) or ():
            p = f.parts
            if "dist-info" not in p[0]:
                continue
            inside = "licenses" in p or f.name.upper().startswith(("LICEN", "COPYING", "NOTICE", "AUTHORS"))
            if inside and f.suffix != ".py" and "Commercial" not in f.name and Path(f.locate()).is_file():
                dst = to / lib / Path(*p[p.index("licenses") + 1:] if "licenses" in p else p[-1:])
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f.locate(), dst)
    lic = Path(sys.base_prefix) / "LICENSE.txt"
    if lic.is_file():
        (to / "Python").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(lic, to / "Python" / "LICENSE.txt")
    missing = [x for x in LIBS if x not in ("PySide6_Essentials", "shiboken6") and not (to / x).is_dir()]
    if missing:
        raise SystemExit(f"Brak tekstów licencji: {missing}")


def target() -> Path:
    """Otwartego programu nie da się podmienić, więc nowa wersja ląduje wtedy obok niego."""
    exe = DIST / "LaserPilot" / "LaserPilot.exe"
    try:
        if exe.exists():
            exe.open("r+b").close()
        return DIST
    except PermissionError:
        print("LaserPilot jest uruchomiony, więc zostawiam go i buduję obok.")
        return DIST / f"LaserPilot-{__version__}"


def main() -> int:
    out = target()
    data = [("jezyki", "jezyki"), ("laserpilot/zasoby", "laserpilot/zasoby"), *((d, ".") for d in DOCS)]
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--name", "LaserPilot",
           "--icon", str(make_icon()), "--version-file", str(version_file()), "--distpath", str(out),
           "--workpath", str(BUILD / "praca"), "--specpath", str(BUILD), "--log-level", "WARN"]
    for a, b in data:
        cmd += ["--add-data", f"{ROOT / a}{os.pathsep}{b}"]
    for m in SKIP:
        cmd += ["--exclude-module", m]
    subprocess.run([*cmd, str(ROOT / "start_exe.py")], check=True, cwd=ROOT)
    new = out / "LaserPilot"
    licences(new / "licencje")
    for d in DOCS:
        shutil.copyfile(ROOT / d, new / d)
    for d in DRIVERS:                    # tylko te, które producent pozwala rozpowszechniać
        shutil.copytree(ROOT / "sterowniki" / d, new / "sterowniki" / d)
    shutil.copyfile(ROOT / "sterowniki" / "CZYTAJ.txt", new / "sterowniki" / "CZYTAJ.txt")
    rep = BUILD / "samokontrola.txt"
    rep.write_text("Program nie zapisał raportu.\n", encoding="utf-8")
    code = subprocess.run([str(new / "LaserPilot.exe"), "--test", str(rep)], timeout=90).returncode
    print(rep.read_text(encoding="utf-8"))
    if code:
        return code
    z = DIST / f"LaserPilot-{__version__}-windows.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as f:
        for p in sorted(new.rglob("*")):
            if p.is_file():
                f.write(p, Path("LaserPilot") / p.relative_to(new))
    print(f"{new / 'LaserPilot.exe'}\n{z.name}: {z.stat().st_size / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
