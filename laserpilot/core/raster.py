"""Obrazy: przygotowanie skali szarości, rozpraszanie (dithering), trasowanie."""
from __future__ import annotations

import io

import cv2
import numpy as np
from PIL import Image

from ..i18n import tr
from . import geometry as g

Image.MAX_IMAGE_PIXELS = 400_000_000

# jądra rozpraszania błędu: (dx, dy, waga)
KERNELS = {
    "floyd": [(1, 0, 7 / 16), (-1, 1, 3 / 16), (0, 1, 5 / 16), (1, 1, 1 / 16)],
    "atkinson": [(1, 0, 1 / 8), (2, 0, 1 / 8), (-1, 1, 1 / 8), (0, 1, 1 / 8), (1, 1, 1 / 8),
                 (0, 2, 1 / 8)],
    "jarvis": [(1, 0, 7 / 48), (2, 0, 5 / 48), (-2, 1, 3 / 48), (-1, 1, 5 / 48), (0, 1, 7 / 48),
               (1, 1, 5 / 48), (2, 1, 3 / 48), (-2, 2, 1 / 48), (-1, 2, 3 / 48), (0, 2, 5 / 48),
               (1, 2, 3 / 48), (2, 2, 1 / 48)],
    "stucki": [(1, 0, 8 / 42), (2, 0, 4 / 42), (-2, 1, 2 / 42), (-1, 1, 4 / 42), (0, 1, 8 / 42),
               (1, 1, 4 / 42), (2, 1, 2 / 42), (-2, 2, 1 / 42), (-1, 2, 2 / 42), (0, 2, 4 / 42),
               (1, 2, 2 / 42), (2, 2, 1 / 42)],
    "sierra": [(1, 0, 5 / 32), (2, 0, 3 / 32), (-2, 1, 2 / 32), (-1, 1, 4 / 32), (0, 1, 5 / 32),
               (1, 1, 4 / 32), (2, 1, 2 / 32), (-1, 2, 2 / 32), (0, 2, 3 / 32), (1, 2, 2 / 32)],
}


def open_gray(png: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(png))
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)
    return im.convert("L")


def adjust(im: Image.Image, p: dict, negative=False) -> Image.Image:
    v = np.arange(256, dtype=float)
    c = p.get("contrast", 0) / 100.0
    v = (v - 127.5) * (1 + c if c <= 0 else 1 / max(0.01, 1 - c)) + 127.5
    v += p.get("brightness", 0) * 1.275
    v = np.clip(v, 0, 255)
    v = 255 * (v / 255) ** (1 / max(0.05, p.get("gamma", 1.0)))
    if bool(p.get("invert")) != negative:
        v = 255 - v
    return im.point(np.clip(np.round(v), 0, 255).astype(np.uint8).tolist())


def sample(shape_p: dict, m, step: float, vertical=False, negative=False):
    """Próbkuje obraz na siatkę step x step w układzie dokumentu.

    Zwraca (tablica uint8 [wiersze, kolumny], x0, y0) - 0 = czarny (pełna moc).
    Dla vertical=True tablica jest transponowana: wiersz = kolumna skanu Y.
    """
    im = adjust(open_gray(shape_p["png"]), shape_p, negative)
    w, h = shape_p["w"], shape_p["h"]
    corners = [g.apply(m, sx * w / 2, sy * h / 2) for sx in (-1, 1) for sy in (-1, 1)]
    x0, x1 = min(c[0] for c in corners), max(c[0] for c in corners)
    y0, y1 = min(c[1] for c in corners), max(c[1] for c in corners)
    W, H = max(1, round((x1 - x0) / step)), max(1, round((y1 - y0) / step))
    if W * H > 300_000_000:
        raise ValueError(tr("Obraz jest zbyt duży dla wybranego interwału linii."))
    # zmniejszenie z uśrednianiem, żeby drobne szczegóły nie ginęły
    sx = np.hypot(m[0], m[1]) * w / im.width
    sy = np.hypot(m[2], m[3]) * h / im.height
    rx, ry = min(1.0, sx / step), min(1.0, sy / step)
    if rx < 0.999 or ry < 0.999:
        im = im.resize((max(1, round(im.width * rx)), max(1, round(im.height * ry))),
                       Image.Resampling.BOX)
    # piksel wyjściowy -> mm dokumentu -> mm lokalne -> piksel źródłowy
    to_px = (im.width / w, 0, 0, im.height / h, im.width / 2, im.height / 2)
    t = g.mul(to_px, g.mul(g.inv(m), (step, 0, 0, step, x0, y0)))
    out = im.transform((W, H), Image.Transform.AFFINE, (t[0], t[2], t[4], t[1], t[3], t[5]),
                       resample=Image.Resampling.BILINEAR, fillcolor=255)
    a = np.asarray(out)
    if abs(m[1]) > 1e-9 or abs(m[2]) > 1e-9:       # obrócony: wytnij tło poza obrazem
        mask = Image.new("L", im.size, 255).transform(
            (W, H), Image.Transform.AFFINE, (t[0], t[2], t[4], t[1], t[3], t[5]), fillcolor=0)
        a = np.where(np.asarray(mask) > 127, a, 255).astype(np.uint8)
    return (a.T if vertical else a), x0, y0


def diffuse(a: np.ndarray, kernel) -> np.ndarray:
    """Rozpraszanie błędu liczone ukośnymi frontami (wektorowo). Zwraca maskę bool: True = pal."""
    H, W = a.shape
    pad = 2
    buf = np.zeros((H + pad, W + 2 * pad), dtype=np.float32)
    buf[:H, pad:pad + W] = a
    out = np.zeros((H, W), bool)
    # t = kolumna + 3*wiersz: piksele o równym t są od siebie niezależne
    for t in range(W + 3 * (H - 1)):
        r0, r1 = max(0, -(-(t - W + 1) // 3)), min(H - 1, t // 3)
        if r0 > r1:
            continue
        r = np.arange(r0, r1 + 1)
        c = t - 3 * r + pad
        v = buf[r, c]
        dark = v < 128
        out[r, c - pad] = dark
        err = v - np.where(dark, 0.0, 255.0)
        for dx, dy, wgt in kernel:
            buf[r + dy, c + dx] += err * wgt
    return out


def dither(a: np.ndarray, mode: str, step: float, lpi=40.0, angle=22.5) -> np.ndarray:
    """a: uint8, 0 = czarny. Zwraca maskę bool (True = laser włączony)."""
    H, W = a.shape
    if mode == "threshold":
        return a < 128
    if mode in KERNELS:
        return diffuse(a, KERNELS[mode])
    if mode == "ordered":
        b = np.array([[0]])
        for _ in range(3):
            b = np.block([[4 * b, 4 * b + 2], [4 * b + 3, 4 * b + 1]])
        thr = (b + 0.5) * 255 / 64
        return a < np.tile(thr, (H // 8 + 1, W // 8 + 1))[:H, :W]
    if mode == "random":
        return a < np.random.default_rng(1).integers(1, 255, a.shape)
    if mode in ("halftone", "newsprint"):
        cell = 25.4 / max(1.0, lpi) / step          # rozmiar komórki w pikselach
        th = np.radians(angle)
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        u = (xx * np.cos(th) + yy * np.sin(th)) * np.pi / cell
        v = (-xx * np.sin(th) + yy * np.cos(th)) * np.pi / cell
        if mode == "halftone":
            s = (np.cos(2 * u) + np.cos(2 * v)) / 4 + 0.5
        else:
            s = np.abs(np.cos(u))                   # linie zamiast kropek
        # wyrównanie rozkładu, aby pokrycie odpowiadało jasności
        rank = np.interp(s, np.quantile(s[::max(1, H // 500), ::max(1, W // 500)],
                                        np.linspace(0, 1, 256)), np.linspace(0, 255, 256))
        return a.astype(np.float32) + 0.5 < rank
    raise ValueError(tr("Nieznany tryb rastra: {mode}", mode=mode))


def to_png(im: Image.Image) -> bytes:
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def load_image_file(path: str) -> tuple[bytes, float, float]:
    """(png, szerokość mm, wysokość mm) z uwzględnieniem DPI pliku i orientacji EXIF."""
    from PIL import ImageOps
    im = ImageOps.exif_transpose(Image.open(path))
    dpi = im.info.get("dpi", (96, 96))
    dx = float(dpi[0]) if dpi and dpi[0] and dpi[0] > 10 else 96.0
    dy = float(dpi[1]) if dpi and dpi[1] and dpi[1] > 10 else 96.0
    keep_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
    im = im.convert("RGBA" if keep_alpha else "L")
    return to_png(im), im.width * 25.4 / dx, im.height * 25.4 / dy


def trace(shape_p: dict, threshold=128, cutoff=0, smooth=1.0, min_area=4.0, simplify=0.6):
    """Trasowanie obrazu do konturów: lista pierścieni w układzie lokalnym obrazu [mm]."""
    a = np.asarray(adjust(open_gray(shape_p["png"]), shape_p))
    k = 1 if max(a.shape) > 2500 else 2                    # nadpróbkowanie = gładszy kontur
    if k > 1:
        a = cv2.resize(a, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
    if smooth > 0:
        a = cv2.GaussianBlur(a, (0, 0), smooth * k)
    mask = ((a <= threshold) & (a >= cutoff)).astype(np.uint8)
    mask = np.pad(mask, 1)
    found, _ = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    sx, sy = shape_p["w"] / (a.shape[1]), shape_p["h"] / (a.shape[0])
    rings = []
    for c in found:
        if cv2.contourArea(c) < min_area * k * k:
            continue
        q = c[:, 0, :].astype(np.float64)
        if len(q) >= 8:                                     # wygładź schodki pikseli
            q = (np.roll(q, 1, 0) + 2 * q + np.roll(q, -1, 0)) / 4
        q = cv2.approxPolyDP(q.astype(np.float32).reshape(-1, 1, 2), simplify * k / 2, True)
        q = q[:, 0, :].astype(np.float64)
        if len(q) < 3:
            continue
        q = (q - 0.5) * (sx, sy) - (shape_p["w"] / 2, shape_p["h"] / 2)
        rings.append(np.vstack([q, q[:1]]))
    return rings
