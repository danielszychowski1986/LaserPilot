"""Tłumaczenia interfejsu z plików PO (jezyki/*.po).

Tekstem źródłowym jest polski. Każdy może dodać język: wystarczy skopiować jezyki/laserpilot.pot,
np. do de.po, wpisać tłumaczenia (Notatnikiem albo darmowym programem Poedit) i uruchomić program.

    python -m laserpilot.i18n          odświeża laserpilot.pot i dopisuje nowe teksty do plików .po
"""
from __future__ import annotations

import ast
import json
import locale
import os
import re
import string
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "jezyki"
_text: dict[str, str] = {}
lang = "pl"


def user_dir() -> Path:
    base = os.environ.get("LASERPILOT_HOME")
    return (Path(base) if base else Path.home() / ".laserpilot") / "jezyki"


# ------------------------------------------------------------ pliki PO
def _unq(s: str) -> str:
    esc = {"n": "\n", "t": "\t", "r": "\r"}
    return re.sub(r"\\(.)", lambda m: esc.get(m[1], m[1]), s.strip()[1:-1], flags=re.S)


def _quote(s: str) -> str:
    def q(t):
        return '"' + t.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t") + '"'
    parts = s.splitlines(True)
    return q(s) if len(parts) < 2 else '""\n' + "\n".join(q(p) for p in parts)


def read_po(path) -> dict[str, str]:
    """msgid -> msgstr; pusty klucz to nagłówek. Wpisy „fuzzy” (niepewne) są pomijane."""
    out, cur, key, fuzzy = {}, {}, None, False

    def flush():
        nonlocal cur, fuzzy, key
        if "msgid" in cur and (not fuzzy or cur["msgid"] == ""):
            out[cur["msgid"]] = cur.get("msgstr", "")
        cur, fuzzy, key = {}, False, None

    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        t = line.strip()
        if t.startswith("#"):
            if "msgstr" in cur:
                flush()
            fuzzy = fuzzy or (t.startswith("#,") and "fuzzy" in t)
        elif t.startswith("msgid "):
            if "msgstr" in cur:
                flush()
            key = "msgid"
            cur[key] = _unq(t[6:])
        elif t.startswith("msgstr "):
            key = "msgstr"
            cur[key] = _unq(t[7:])
        elif t.startswith('"') and key:
            cur[key] += _unq(t)
    flush()
    return out


def header(d: dict[str, str]) -> dict[str, str]:
    return {k.strip(): v.strip() for k, _, v in (ln.partition(":") for ln in d.get("", "").splitlines()) if v}


def fields(s: str) -> set[str]:
    """Nazwy pól {…} w tekście; ValueError przy uszkodzonych nawiasach."""
    return {re.split(r"[.\[]", n)[0] for _, n, _, _ in string.Formatter().parse(s) if n is not None}


def usable(src: str, dst: str) -> bool:
    """Tłumaczenie z brakującym lub zmienionym polem {…} zepsułoby program - wtedy zostaje polski."""
    if not dst:
        return False
    try:
        return "{" not in src or fields(src) >= fields(dst)
    except ValueError:
        return False


# ------------------------------------------------------------ wybór języka
def available() -> dict[str, str]:
    """kod -> nazwa języka; pliki użytkownika mają pierwszeństwo przed dostarczonymi."""
    out = {"pl": "Polski"}
    for d in (DIR, user_dir()):
        for f in sorted(d.glob("*.po")) if d.is_dir() else []:
            try:
                out[f.stem] = header(read_po(f)).get("X-Language-Name") or f.stem
            except (OSError, UnicodeDecodeError):
                continue
    return out


def _file(code: str) -> Path | None:
    for d in (user_dir(), DIR):
        if (d / f"{code}.po").is_file():
            return d / f"{code}.po"
    return None


def _system() -> str:
    try:
        import ctypes
        n = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
    except (AttributeError, OSError):
        n = os.environ.get("LANG", "")
    return n or "pl"


def choose(want: str = "auto") -> str:
    """Kod języka do użycia: wybrany, systemowy albo angielski."""
    have = available()
    if want != "auto":
        return want if want in have else "pl"
    s = _system().replace("-", "_").split(".")[0]
    for c in (s, s.split("_")[0], "en"):
        if c in have:
            return c
    return "pl"


def load(want: str = "auto") -> str:
    global lang
    lang = choose(want)
    _text.clear()
    # w niepełnym tłumaczeniu brakujące teksty są po angielsku
    for code in () if lang == "pl" else ("en", lang) if lang != "en" else ("en",):
        try:
            if f := _file(code):
                _text.update({k: v for k, v in read_po(f).items() if k and usable(k, v)})
        except (OSError, UnicodeDecodeError):
            continue
    return lang


def _configured() -> str:
    if v := os.environ.get("LASERPILOT_LANG"):
        return v
    try:
        d = json.loads((user_dir().parent / "ustawienia.json").read_text(encoding="utf-8"))
        return d.get("ui", {}).get("lang", "auto")
    except (OSError, ValueError, AttributeError):
        return "auto"


def tr(text: str, /, **kw) -> str:
    """Tekst w wybranym języku; pola {nazwa} są wypełniane wartościami kw."""
    t = _text.get(text, text)
    if not kw:
        return t
    try:
        return t.format(**kw)
    except (KeyError, IndexError, ValueError):
        return text.format(**kw)


# ------------------------------------------------------------ narzędzie dla tłumaczy
def extract() -> dict[str, list[str]]:
    """Wszystkie teksty tr("...") z kodu: tekst -> miejsca użycia."""
    out: dict[str, list[str]] = {}
    for f in sorted((ROOT / "laserpilot").rglob("*.py")):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "tr" and n.args:
                a = n.args[0]
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    out.setdefault(a.value, []).append(f"{f.relative_to(ROOT).as_posix()}:{n.lineno}")
                elif f.name != "i18n.py":
                    raise SystemExit(f"{f}:{n.lineno}: tr() wymaga stałego tekstu")
    return out


HEAD = """Project-Id-Version: LaserPilot {ver}
Language: {code}
MIME-Version: 1.0
Content-Type: text/plain; charset=UTF-8
Content-Transfer-Encoding: 8bit
X-Language-Name: {name}
"""
NOTE = """# LaserPilot - plik tłumaczenia / translation file
#
# PL: Skopiuj ten plik pod nazwą z kodem języka (np. de.po), uzupełnij pola msgstr i zapisz w UTF-8
#     w folderze „jezyki” programu albo w %USERPROFILE%\\.laserpilot\\jezyki. W nagłówku wpisz kod
#     i nazwę języka. Nie zmieniaj pól w nawiasach {...}. Puste wpisy będą po angielsku.
# EN: Copy this file under your language code (e.g. de.po), fill in the msgstr lines and save it as
#     UTF-8 in the program's "jezyki" folder or in %USERPROFILE%\\.laserpilot\\jezyki. Set the
#     language code and name in the header. Keep the {...} fields unchanged. Empty entries stay English.
#     The source text (msgid) is Polish; the English version is given in the "#. EN:" lines.
#     The free Poedit editor opens this file directly.
"""


def write_po(path, texts: dict[str, list[str]], old: dict[str, str], code="", name="") -> int:
    from . import __version__
    h = header(old)
    head = HEAD.format(ver=__version__, code=h.get("Language") or code, name=h.get("X-Language-Name") or name)
    en = {}
    if Path(path).stem != "en" and (DIR / "en.po").is_file():
        en = read_po(DIR / "en.po")         # podpowiedź dla tłumaczy, którzy nie znają polskiego
    rows = [NOTE + "msgid " + '""\nmsgstr ' + _quote(head)]
    for t, where in texts.items():
        r = ["#. EN: " + ln if i == 0 else "#. " + ln for i, ln in enumerate(en.get(t, "").splitlines()) if ln]
        r += ["#: " + " ".join(where[:3])] * bool(where) + ["#, python-brace-format"] * ("{" in t)
        rows.append("\n".join(r + ["msgid " + _quote(t), "msgstr " + _quote(old.get(t, ""))]))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("\n\n".join(rows) + "\n", encoding="utf-8", newline="\n")
    return sum(1 for t in texts if not old.get(t))


def update(dirs=None) -> list[str]:
    texts, msg = extract(), []
    write_po(DIR / "laserpilot.pot", texts, {})
    msg.append(f"laserpilot.pot: {len(texts)} tekstów")
    for d in dirs or (DIR,):
        for f in sorted(Path(d).glob("*.po")):
            old = read_po(f)
            miss = write_po(f, texts, old, f.stem, f.stem)
            bad = [t for t in texts if old.get(t) and not usable(t, old[t])]
            msg.append(f"{f.name}: brakuje {miss}, błędne pola {{}}: {len(bad)}")
            msg += ["   " + b[:90] for b in bad]
    return msg


def new_file(code: str, name: str) -> Path:
    """Plik do tłumaczenia w folderze użytkownika; istniejący tylko uzupełnia o nowe teksty."""
    if not re.fullmatch(r"[a-z]{2,3}(_[A-Za-z]{2,4})?", code) or code == "pl":
        raise ValueError(tr("Kod języka to dwie lub trzy małe litery, np. de, uk, pt_BR."))
    p = user_dir() / f"{code}.po"
    src = p if p.is_file() else DIR / f"{code}.po"
    tpl = {k: [] for k in read_po(DIR / "laserpilot.pot") if k}
    write_po(p, tpl, read_po(src) if src.is_file() else {}, code, name or code)
    return p


load(_configured())

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print("\n".join(update()))
