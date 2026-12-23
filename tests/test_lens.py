"""Korekcja obiektywu szerokokątnego na sztucznej kamerze o znanych zniekształceniach."""
import cv2
import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent

from laserpilot.core import lens
from tests.test_ui import wait, win  # noqa: F401

W, H = 1200, 676
TRUE = {"normal": lens.Lens("normal", np.array([[560., 0, 606], [0, 563, 331], [0, 0, 1]]),
                            np.array([-.28, .09, .0005, -.0004, -.012]), (W, H)),
        "fisheye": lens.Lens("fisheye", np.array([[390., 0, 594], [0, 390, 341], [0, 0, 1]]),
                             np.array([-.02, .004, -.002, .0002]), (W, H))}
HIGH = {"normal": 560, "fisheye": 420}                    # wysokość kamery nad stołem [mm]


def pose(L, rv, center, mid, s=1.0):
    """Płaszczyzna przed kamerą: piksele wzoru (s mm) -> obraz idealny."""
    R = cv2.Rodrigues(np.float64(rv))[0]
    return L.K @ np.column_stack([R[:, 0] * s, R[:, 1] * s, np.float64(center) - R @ np.array([*mid, 0.0])])


_grids = {}


def photo(kind, src, M):
    """Zdjęcie płaskiego wzoru zrobione tym obiektywem."""
    L = TRUE[kind]
    if kind not in _grids:
        yy, xx = np.mgrid[0:H + 4:4, 0:W + 4:4]
        q = np.nan_to_num(L.ideal(np.column_stack([xx.ravel(), yy.ravel()])), nan=-1e6).reshape(*xx.shape, 2).astype(np.float32)
        px, py = np.meshgrid(np.arange(W, dtype=np.float32) / 4, np.arange(H, dtype=np.float32) / 4)
        _grids[kind] = np.dstack([cv2.remap(q[..., i], px, py, cv2.INTER_LINEAR) for i in (0, 1)]).reshape(-1, 2)
    p = np.column_stack([_grids[kind], np.ones(W * H)]) @ np.linalg.inv(M).T
    m = (p[:, :2] / p[:, 2:]).astype(np.float32).reshape(H, W, 2)
    return cv2.remap(src, m[..., 0], m[..., 1], cv2.INTER_LINEAR, borderValue=(150,) * 3)


def board(px=40):
    a = np.full((9 * px, 12 * px), 255, np.uint8)
    for j in range(7):
        for i in range(10):
            if (i + j) % 2 == 0:
                a[(j + 1) * px:(j + 2) * px, (i + 1) * px:(i + 2) * px] = 0
    return a


@pytest.fixture(scope="module")
def photos():
    out, rnd = {}, np.random.default_rng(1)
    for kind, L in TRUE.items():
        z = 700 if kind == "normal" else 440
        hw, hh = W / 2 / L.K[0, 0] * z, H / 2 / L.K[1, 1] * z
        out[kind] = [np.clip(photo(kind, board(), pose(L, rnd.uniform(-.35, .35, 3), (x * hw * .8, y * hh * .72, z),
                                                       (150, 113), .63)) + rnd.normal(0, 2, (H, W)), 0, 255).astype(np.uint8)
                     for x in (-1, -.4, .4, 1) for y in (-1, 0, 1)]
    return out


def bed_view(kind):
    return pose(TRUE[kind], (.06, -.05, .02), (0, 0, HIGH[kind]), (450, 300))


def on_photo(kind, pts):
    return TRUE[kind].raw(cv2.perspectiveTransform(np.float64(pts).reshape(-1, 1, 2), bed_view(kind)).reshape(-1, 2))


@pytest.mark.parametrize("kind", list(TRUE))
def test_correction_makes_the_whole_bed_accurate(kind, photos):
    shots = []
    for im in photos[kind]:
        c = lens.find_board(im)
        if c is not None and lens.is_new(c, shots, (W, H)):
            shots.append(c)
    assert len(shots) >= 9
    L = lens.solve(shots, (W, H))
    L = lens.Lens.from_dict(L.to_dict())                  # tak jak po zapisaniu w ustawieniach
    assert L.rms < .5                                     # liczy się dokładność na stole, a nie to, który opis wygrał
    grid = np.array([(x, y) for x in range(30, 880, 60) for y in range(30, 580, 60)], float)
    four = np.float32([[50, 50], [850, 50], [850, 550], [50, 550]])
    err = []
    for l_ in (None, L):
        h = cv2.getPerspectiveTransform(np.float32(lens.corrected(on_photo(kind, four), l_)), four)
        q = cv2.perspectiveTransform(lens.corrected(on_photo(kind, grid), l_).reshape(-1, 1, 2), h).reshape(-1, 2)
        err.append(np.hypot(*(q - grid).T).max())
    assert err[0] > 15 and err[1] < 1.2, err              # milimetry na stole 900 x 600


def test_ideal_and_raw_are_inverse():
    for L in TRUE.values():
        p = np.array([(x, y) for x in range(100, W, 200) for y in range(100, H, 150)], float)
        assert np.allclose(L.raw(L.ideal(p)), p, atol=.01)


def test_bad_input_is_refused():
    c = np.array([(x * 20 + 100, y * 20 + 100) for y in range(6) for x in range(9)], float)
    with pytest.raises(ValueError):
        lens.solve([c] * 3, (W, H))
    assert not lens.is_new(c + 5, [c], (W, H)) and lens.is_new(c + (200, 0), [c], (W, H))
    assert not lens.is_new(c[::-1], [c], (W, H)) and lens.coverage([], (W, H)) == 0
    assert lens.Lens.from_dict({}) is None and lens.Lens.from_dict({"model": "normal", "k": [1], "d": [], "size": [1, 1]}) is None
    assert lens.find_board(np.full((300, 400, 3), 200, np.uint8)) is None


def test_printed_board_is_recognised(qapp, tmp_path):
    import pypdfium2 as pdfium
    from laserpilot.ui.dialogs import board_pdf
    f = tmp_path / "plansza.pdf"
    board_pdf(str(f))
    d = pdfium.PdfDocument(str(f))
    assert len(d) == 1 and d[0].get_size() == pytest.approx((842, 595), abs=1.5)
    a = d[0].render(scale=100 / 25 / 72 * 25.4, grayscale=True).to_numpy()
    c = lens.find_board(np.ascontiguousarray(a.reshape(a.shape[0], a.shape[1])))
    assert c is not None and np.hypot(*(c[1] - c[0])) == pytest.approx(100, abs=.5)      # pole 25 mm
    d.close()


def test_whole_flow_in_the_window(win, qapp, photos, monkeypatch):
    from laserpilot.ui import dialogs
    from laserpilot.ui.dialogs import CameraDialog
    msgs = []
    monkeypatch.setattr(dialogs, "warn", lambda w, t, *a, **k: msgs.append(t))
    kind, dev = "fisheye", win.settings.device
    dev.cam_h = [1.0] * 9
    d = CameraDialog(win)
    d.show()
    d.set_frame(cv2.cvtColor(photos[kind][0], cv2.COLOR_GRAY2BGR))
    d.b_scan.click()
    for im in photos[kind]:                               # plansza leży nieruchomo, więc zdjęcie robi się samo
        fr, n = cv2.cvtColor(im, cv2.COLOR_GRAY2BGR), len(d.shots)
        for _ in range(3):
            d.set_frame(fr)
            d._look(fr)
            assert wait(qapp, lambda: d._job[0].done(), 5)
    d._look(fr)
    assert len(d.shots) >= 9 and d.b_calc.isEnabled()
    d.b_calc.click()
    assert d.lens and d.lens.model == kind and dev.cam_lens["model"] == kind and dev.cam_h == [], d.lens_info.text()
    # stół z czerwonym kołem poza środkiem, tam gdzie obiektyw wygina obraz najmocniej
    bed = np.full((600, 900, 3), 255, np.uint8)
    cv2.circle(bed, (120, 480), 12, (0, 0, 255), -1)
    d.set_frame(photo(kind, bed, bed_view(kind)))
    want = on_photo(kind, [dev.from_machine(a.value(), b.value()) for a, b in d.f])
    d.calib()
    for i, flat in enumerate((True, False, True, False)):  # klikać można w obraz przed korekcją i po niej
        d.flat.setChecked(flat)
        pm = d.img.pixmap()
        x, y = d._shown([want[i]], pm.width(), pm.height())[0]
        p = QPointF(x + (d.img.width() - pm.width()) / 2, y + (d.img.height() - pm.height()) / 2)
        d._click(QMouseEvent(QEvent.Type.MouseButtonPress, p, p, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                             Qt.KeyboardModifier.NoModifier))
    assert len(dev.cam_h) == 9 and dev.cam_size == [W, H], d.info.text()
    assert np.allclose(d.pts, want, atol=.5)
    for fr in (d.frame, cv2.resize(d.frame, (W // 2, H // 2), interpolation=cv2.INTER_AREA)):    # także inna rozdzielczość
        d.frame = fr
        d.overlay()
        im = win.canvas.camera.toImage()
        k = im.width() / 900
        red = [(x, y) for x in range(60, 180, 2) for y in range(420, 540, 2)
               if (q := im.pixelColor(int(x * k), int(y * k))).red() > 200 and q.green() < 120]
        assert np.mean(red, axis=0) == pytest.approx((120, 480), abs=1.5)
    d.frame = np.zeros((480, 640, 3), np.uint8)            # inne proporcje: odmowa zamiast złego obrazu
    d.overlay()
    assert len(msgs) == 1 and "proporcjach" in msgs[0]
    d2 = CameraDialog(win)
    assert d2.lens is not None and d2.flat.isChecked()
    monkeypatch.setattr(dialogs, "ask", lambda *a, **k: True)
    d2.drop_lens()
    assert dev.cam_lens == {} and dev.cam_h == [] and not d2.flat.isEnabled()
    d.close()
    d2.close()
