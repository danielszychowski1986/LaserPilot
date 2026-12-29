"""Płytki Lihuiyu (M2 Nano i pokrewne): kody, zadania, rozmowa z płytką, pauza i STOP na symulatorze."""
import threading
import time

import numpy as np
import pytest

from laserpilot import drivers
from laserpilot.core.devices import Device, new_device
from laserpilot.core.job import Aborted, JobError, JobOptions, LinkError
from laserpilot.core.model import Cut, Document, Shape
from laserpilot.core.planner import Op, Plan, Row, build_plan
from laserpilot.lihuiyu import codes, egv
from laserpilot.lihuiyu.codes import MIL, Decoder, distance, speed_code
from laserpilot.lihuiyu.link import NOT_HOMED, LihuiyuLink
from laserpilot.lihuiyu.simulator import LihuiyuSim, SimTransport

SQ = [[50, 60], [80, 60], [80, 80], [50, 80], [50, 60]]


@pytest.fixture
def dev():
    d = new_device("m2")
    d.link = "sim"
    return d


def vec(*polys, **kw):
    return Op("vector", Cut(**{"speed": 20, "max_power": 40, "air": False, **kw}), 0, (0, 0, 0), "C00",
              [np.array(q, float) for q in polys])


def rows(kind="hscan", gray=False, on=((100, 0, 100),), e=(100, 110, 120, 130), step=0.1, flip=True, **kw):
    kw = {"speed": 200, "max_power": 100, "air": False, "mode": "fill", "bidir": flip, **kw}
    out = [Row(100 + i * step, np.array(e[::-1] if flip and i % 2 else e, float),
               np.array(o[::-1] if flip and i % 2 else o, float))
           for i, o in enumerate(on)]
    return Op(kind, Cut(**kw), 1, (0, 0, 0), "C01", rows=out, gray=gray)


def job(dev, *ops, opt=None):
    return egv.build_job(Plan(list(ops)), dev, opt or JobOptions())


def play(j, board="M2"):
    """Odcinki z włączonym laserem i wszystkie ruchy, tak jak rozumie je płytka."""
    out = []
    d = Decoder(board, move=lambda *a: out.append(a))
    d.x, d.y = j.start
    for s in j:
        if not s.startswith(b"AT"):
            for p in egv.packets(s):
                assert len(p) == 30
                d.packet(p)
            assert d.finished
    assert not d.unknown
    return [a[:4] for a in out if a[4]], out, d


def length(lit):
    return sum(max(abs(c - a), abs(d - b)) for a, b, c, d in lit) * MIL


# ------------------------------------------------------------ kody
def test_distance():
    assert [distance(v) for v in (1, 25, 26, 51, 52, 254, 255, 256, 600)] == \
        [b"a", b"y", b"|a", b"|z", b"052", b"254", b"z", b"za", b"zz090"]
    d = Decoder()
    for v in range(1, 1200):
        d.x = 0
        d.packet(b"IB" + distance(v) + b"S1P")
        assert d.x == v


def test_crc():
    assert codes.crc(b"123456789") == 0xA1               # wzorcowa wartość CRC-8/MAXIM


@pytest.mark.parametrize("args, code", [
    # wartości sprawdzone z niezależnym programem MeerK40t
    (("M2", 10), b"CV1151911011002218"), (("M2", 5), b"CV2352371006000223C"), (("M3", 50), b"CV2112432051000031"),
    (("M2", 150), b"CV2232514128000004"), (("A", 10), b"CV2330241"), (("M", 20), b"CV1752231"),
    (("B2", 20), b"CV1321751021001126"), (("M2", 200, 4), b"V2272523G004"),
    (("M2", 400, 10, False), b"V2282544G010")])
def test_speed_codes(args, code):
    assert speed_code(*args) == code
    d = Decoder(args[0])
    d.packet((b"I" + code).ljust(30, b"N"))
    assert d.speed == pytest.approx(args[1], rel=0.02)


def test_speed_limits(dev):
    assert codes.speed_ok("M2", 1) and not codes.speed_ok("M2", 0.3) and not codes.speed_ok("M1", 4)
    assert not codes.speed_ok("B2", 8) and codes.speed_ok("B2", 10)
    for v in (0, -1, float("nan"), 300):
        with pytest.raises(JobError):
            job(dev, vec(SQ, speed=v))
    with pytest.raises(JobError):
        job(dev, rows(speed=600))
    job(dev, rows(speed=500))


# ------------------------------------------------------------ zadania
@pytest.mark.parametrize("right, front", [(False, False), (True, False), (False, True), (True, True)])
def test_square_in_every_corner(dev, right, front):
    dev.origin_right, dev.origin_front = right, front
    lit, _, d = play(job(dev, vec(SQ)))
    a = np.array(lit) * MIL
    xs, ys = (dev.width - 80, dev.width - 50) if right else (50, 80), \
             (dev.height - 80, dev.height - 60) if front else (60, 80)
    assert a[:, ::2].min() == pytest.approx(xs[0], abs=0.03) and a[:, ::2].max() == pytest.approx(xs[1], abs=0.03)
    assert a[:, 1::2].min() == pytest.approx(ys[0], abs=0.03) and a[:, 1::2].max() == pytest.approx(ys[1], abs=0.03)
    assert length(lit) == pytest.approx(100, abs=0.2) and d.speed == pytest.approx(20, rel=0.01)


def test_any_line_stays_within_one_step(dev):
    rng = np.random.default_rng(1)
    q = rng.random((40, 2)) * [120, 80] + 5
    lit, _, _ = play(job(dev, vec(q)))
    s = np.array(lit, float)
    for p in np.round(q / MIL):                          # każdy wierzchołek leży na torze
        u = s[:, 2:] - s[:, :2]
        t = np.clip(((p - s[:, :2]) * u).sum(1) / (u * u).sum(1), 0, 1)
        assert np.hypot(*(s[:, :2] + t[:, None] * u - p).T).min() < 1e-6
    for a, b, c, d in lit[::50]:                         # a środki odcinków leżą na rysunku
        p, u = np.array([a + c, b + d]) / 2 * MIL, np.diff(q, axis=0)
        t = np.clip(((p - q[:-1]) * u).sum(1) / (u * u).sum(1), 0, 1)
        assert np.hypot(*(q[:-1] + t[:, None] * u - p).T).min() < 1.01 * MIL
    # każdy odcinek biegnie wzdłuż osi albo dokładnie pod kątem 45 stopni
    assert all(x0 == x1 or y0 == y1 or abs(x1 - x0) == abs(y1 - y0) for x0, y0, x1, y1 in lit)


@pytest.mark.parametrize("jump", [True, False])
def test_travel_is_never_lit(dev, jump):
    dev.m2_jump = jump
    near = [[84, 80], [84, 60]]
    j = job(dev, vec(SQ, near, [[200, 20], [200, 20.5], [260, 20.5]], [[10, 150], [40, 150]], passes=2))
    lit, every, _ = play(j)
    assert len(j) == (1 if jump else 4)                  # bliski przejazd mieści się w tym samym programie
    assert length(lit) == pytest.approx(100 + 20 + 60.5 + 30, abs=0.3)
    fast = [a for a in every if a[5] == 0]
    assert fast and not any(a[4] for a in fast)


def test_raster_steps_between_lines(dev):
    j = job(dev, rows(on=((100, 0, 100),) * 6))
    lit, _, d = play(j)
    assert len(j) == 1 and b"G004" in j[0]
    assert length(lit) == pytest.approx(6 * 20, abs=0.2)
    assert sorted({a[1] for a in lit}) == [round((100 + i * 0.1) / MIL) for i in range(6)]


@pytest.mark.parametrize("kind", ["hscan", "vscan"])
@pytest.mark.parametrize("flip", [True, False])
@pytest.mark.parametrize("step", [0.0254, 0.08, 0.3, 1.0])
def test_raster_matches_rows(dev, kind, flip, step):
    rng = np.random.default_rng(5)
    e = [np.sort(rng.random(5) * 40 + 100) for _ in range(15)]
    r = [Row(100 + i * step, (q[::-1] if flip and i % 2 else q), np.array([100., 0, 100, 100])) for i, q in enumerate(e)]
    r[4].on[:] = 0                                       # pusta linia w środku
    op = rows(kind, flip=flip)
    op.rows = r
    lit, _, _ = play(job(dev, op))
    ax = 0 if kind == "hscan" else 1
    want = {}
    for q in r:
        c, k = round(q.c / MIL), np.round(q.e / MIL).astype(int)
        for a, b, on in zip(k, k[1:], q.on):
            if on:
                want.setdefault(c, set()).update(range(min(a, b), max(a, b)))
    got = {}
    for a in lit:
        assert a[1 - ax] == a[3 - ax]
        got.setdefault(a[1 - ax], set()).update(range(min(a[ax], a[2 + ax]), max(a[ax], a[2 + ax])))
    assert got.keys() == want.keys()
    assert max(len(got[c] ^ want[c]) for c in want) <= 1


def test_wide_gaps_become_lines(dev):
    lit, _, _ = play(job(dev, rows(on=((100, 0, 100),) * 3, step=5.0)))
    assert length(lit) == pytest.approx(60, abs=0.2)


def test_scan_offset_moves_opposite_rows(dev):
    dev.scan_offsets = [[200, 0.4]]
    a = [q for q in play(job(dev, rows(on=((100, 100, 100),) * 2)))[0]]
    right, left = [q for q in a if q[2] > q[0]], [q for q in a if q[2] < q[0]]
    assert (right[0][0] - left[-1][2]) * MIL == pytest.approx(0.4, abs=0.03)


# ------------------------------------------------------------ moc
def test_knob_is_always_full(dev):
    lit, _, _ = play(job(dev, vec(SQ, max_power=5)))
    assert length(lit) == pytest.approx(100, abs=0.2)
    assert not play(job(dev, vec(SQ, max_power=0)))[0]
    assert not play(egv.frame_job((10, 10, 50, 40), dev, JobOptions()))[0]


@pytest.mark.parametrize("speed", [5, 100, 200])
def test_pulses_follow_power(dev, speed):
    dev.m2_power = "pulse"
    for p in (10, 35, 80):
        assert length(play(job(dev, vec(SQ, max_power=p, speed=speed)))[0]) == pytest.approx(p, abs=0.6)
    lit = play(job(dev, rows(on=((30, 60, 90),) * 20, gray=True, max_power=90)))[0]
    hit = np.zeros(6000)
    for a in lit:
        hit[min(a[0], a[2]):max(a[0], a[2])] += 1 / 20
    part = [hit[round(k / MIL):round((k + 10) / MIL)].mean() for k in (100, 110, 120)]
    assert part == pytest.approx([0.3, 0.6, 0.9], abs=0.01)


def test_m3_power_command(dev):
    dev.board, dev.m2_power = "M3", "pwm"
    j = job(dev, vec(SQ, max_power=40), vec(SQ, max_power=100))
    assert [s for s in j if s.startswith(b"AT1")] == [b"AT1" + bytes([400 // 254, 400 % 254]),
                                                     b"AT1" + bytes([1000 // 254, 1000 % 254])]
    assert egv.packets(j[0])[0] == j[0].ljust(30, b"\0")


# ------------------------------------------------------------ granice i plik
def test_bounds(dev):
    for q in ([[-1, 5], [20, 5]], [[5, 5], [301, 5]], [[5, 5], [5, 201]]):
        with pytest.raises(JobError, match="pole robocze"):
            job(dev, vec(q))
    job(dev, vec([[0, 0], [300, 200]]))
    rel = JobOptions("current", anchor=(0, 0), at=(290.0, 5.0))
    with pytest.raises(JobError, match="pole robocze"):
        job(dev, vec([[0, 0], [20, 0]]), opt=rel)
    job(dev, vec([[0, 0], [20, 0]]), opt=JobOptions("current", anchor=(0, 0)))   # położenie nieznane


def test_scale_and_rotary(dev):
    dev.m2_scale_x = 1.02
    assert max(a[2] for a in play(job(dev, vec(SQ)))[0]) == round(80 * 1.02 / MIL)
    dev.m2_scale_x, dev.rotary, dev.rotary_axis = 1.0, True, "y"
    dev.rotary_mm_per_rev, dev.rotary_diameter = 100.0, 100 / np.pi / 2
    assert max(a[3] for a in play(job(dev, vec(SQ)))[0]) == round(160 / MIL)


def test_egv_file(dev):
    j = job(dev, vec(SQ), rows(on=((100, 0, 100),) * 6))
    f = egv.to_file(j)
    assert f.startswith(b"Document type : LHYMICRO-GL file\nFile version: 1.0.01\n") and f.endswith(b"FNSE")
    body = f.split(b"%")[-1]
    assert body.count(b"I") == 1 and body.count(b"FNSE") == 1
    out = []
    d = Decoder("M2", move=lambda *a: out.append(a))
    for c in body:                                         # od zera maszyny, dojazd jest w pliku
        d.packet(bytes([c]))
    lit = [a[:4] for a in out if a[4]]
    assert length(lit) == pytest.approx(length(play(j)[0]), abs=0.01)
    assert np.min(lit, axis=0)[:2] == pytest.approx(np.min([a[:4] for a in play(j)[0]], axis=0)[:2])


def test_notes_and_profile(dev, tmp_path):
    assert Device.from_dict(dict(vars(dev))) == dev
    p = Plan([rows(on=((30, 60, 90),) * 3, gray=True)])
    assert any("pokrętł" in t for t in drivers.notes(p, dev))
    dev.m2_power = "pulse"
    assert not any("pokrętł" in t for t in drivers.notes(p, dev))
    assert isinstance(drivers.build_job(p, dev, JobOptions()), egv.Job)


def test_whole_document(dev):
    doc = Document()
    doc.shapes = [Shape.rect(20, 20, 60, 30), Shape.rect(100, 20, 30, 30)]
    doc.shapes[1].layer = 1
    doc.layer(1).cuts[0].mode = "fill"
    doc.layer(1).cuts[0].speed = 200
    j = drivers.build_job(build_plan(doc), dev, JobOptions())
    lit, _, _ = play(j)
    a = np.array(lit) * MIL
    assert a[:, 0].min() >= 19.9 and a[:, 2].max() <= 130.1 and length(lit) > 1000


# ------------------------------------------------------------ rozmowa z płytką (symulator w tym samym procesie)
@pytest.fixture
def rig(dev):
    s = LihuiyuSim((dev.width, dev.height), speedup=60)
    link = LihuiyuLink(SimTransport(s), dev)
    link.slack = 1 / 15
    link.handshake()
    yield s, link
    s.stop()


def test_home_and_jog(rig):
    s, link = rig
    assert link.status()["alarm"] == NOT_HOMED
    with pytest.raises(LinkError):
        link.jog_abs(10, 10)
    link.home()
    assert s.homes == 1 and s.pos == {"x": 0, "y": 0} and not link.status()["alarm"]
    link.jog_abs(120, 80)
    link.jog_rel(-20, 5)                                 # czeka, aż skończy się poprzedni ruch
    link._settle()
    assert s.pos["x"] == pytest.approx(100_000, abs=30) and s.pos["y"] == pytest.approx(85_000, abs=30)
    link.jog_rel(500, 0)                                 # nie wyjedzie poza stół
    link._settle()
    assert s.pos["x"] == pytest.approx(300_000, abs=30) and s.cut_short == 0
    assert link.status()["x"] == pytest.approx(300, abs=0.03)


def test_job_on_simulator(rig, dev):
    s, link = rig
    j = job(dev, vec(SQ, [[200, 20], [260, 20.5]], passes=2), rows(on=((100, 0, 100),) * 6))
    with pytest.raises(LinkError, match="Zbazuj"):
        link.stream(j)
    link.home()
    link._settle()
    s.speedup, s.jobs_done = 20, 0
    seen, states = [], []
    link.stream(j, lambda a, b: seen.append((a, b)), tick=lambda st: states.append(st))
    assert seen[-1][0] == seen[-1][1] and all(st["running"] for st in states)
    assert s.jobs_done == len(j) and s.cut_short == s.lost == 0 and s.burned_still == 0
    want = play(j)[0]
    assert len(s.trace) == len(want)
    assert np.allclose(np.array(s.trace), np.array(want) * MIL * 1000, atol=1)
    assert link.status()["x"] == pytest.approx(s.pos["x"] / 1000, abs=0.03) and not link.status()["running"]


def test_relative_job_returns(rig, dev):
    s, link = rig
    link.home()
    link.jog_abs(100, 50)
    link._settle()
    opt = JobOptions("current", anchor=(50, 60), at=(100.0, 50.0))
    link.stream(job(dev, vec(SQ), opt=opt))
    link._settle()
    a = np.array(s.trace) / 1000
    assert a[:, 0].min() == pytest.approx(100, abs=0.05) and a[:, 2].max() == pytest.approx(130, abs=0.05)
    assert s.pos["x"] == pytest.approx(100_000, abs=30) and s.pos["y"] == pytest.approx(50_000, abs=30)
    # głowica ustawiona ręką: położenie nieznane, ale zadanie od bieżącego punktu działa
    link.unlock()
    s.trace.clear()
    link.stream(job(dev, vec(SQ), opt=JobOptions("current", anchor=(50, 60))))
    assert length([np.array(t) / 1000 / MIL for t in s.trace]) == pytest.approx(100, abs=0.3)


def test_bad_packets_are_repeated(rig, dev):
    s, link = rig
    link.home()
    s.packets.clear()
    j, sent = job(dev, vec(SQ, [[200, 20], [260, 27]])), s.send

    def noisy(p, n=[0]):
        n[0] += 1
        s.fail_next = 1 if n[0] % 3 == 0 else 0
        sent(p)
    s.send = noisy
    link.stream(j)
    assert np.allclose(np.array(s.trace), np.array(play(j)[0]) * MIL * 1000, atol=1)


def _start(rig, dev, op):
    s, link = rig
    link.home()
    s.speedup = 1.0
    out, ab = {}, threading.Event()

    def go():
        try:
            link.stream(job(dev, op), abort=ab)
        except (Aborted, LinkError) as e:
            out["e"] = e
    t = threading.Thread(target=go)
    t.start()
    end = time.monotonic() + 5
    while not any(b[4] and b[7] for b in list(s.plan)) and time.monotonic() < end:
        time.sleep(0.01)
    return s, link, t, ab, out


def test_pause_and_resume(rig, dev):
    s, link, t, _, out = _start(rig, dev, vec([[5, 5]] + [[5 + i % 2 * 30, 5 + i] for i in range(20)], speed=200))
    link.pause()
    time.sleep(0.15)
    a = dict(s.pos)
    time.sleep(0.2)
    assert s.paused and s.pos == a and link.report()["paused"]
    link.resume()
    s.speedup = 5
    t.join(10)
    assert not t.is_alive() and not out and not s.paused
    assert s.burned_still < 0.01 and s.packets.count(b"PN".ljust(30, b"F")) == 2


@pytest.mark.parametrize("paused", [False, True])
def test_stop_is_immediate(rig, dev, paused):
    s, link, t, ab, out = _start(rig, dev, vec([[5, 5], [290, 5], [290, 190]], speed=10))
    if paused:
        link.pause()
        time.sleep(0.1)
    ab.set()
    link.halt()
    t0 = time.monotonic()
    t.join(5)
    assert time.monotonic() - t0 < 0.5 and isinstance(out["e"], Aborted)
    a = dict(s.pos)
    time.sleep(0.1)
    assert s.pos == a and not s.moving and not s.d.laser and not s.paused
    st = link.status()
    assert st["alarm"] == NOT_HOMED and not st["running"]    # położenie po STOP jest niepewne
    link.home()
    assert not link.status()["alarm"]


def test_lost_cable(rig, dev, monkeypatch):
    from laserpilot.lihuiyu import link as mod
    monkeypatch.setattr(mod, "SILENCE", 0.2)
    s, link, t, _, out = _start(rig, dev, vec(SQ))
    link.t.broken = True
    t.join(8)
    assert not t.is_alive() and "wyłącznikiem" in str(out["e"])
    with pytest.raises(LinkError):
        link.status()


def test_board_without_power(rig):
    s, link = rig
    s.power = False
    with pytest.raises(LinkError, match="zasilania"):
        link.handshake()


def test_usb_framing():
    """Układ CH341 dostaje znacznik A6 przed każdymi 31 bajtami."""
    from laserpilot.lihuiyu.usb import LibUsb

    class Fake:
        sent = []

        def write(self, ep, data, timeout):
            self.sent.append((ep, bytes(data)))

        def read(self, ep, n, timeout):
            return [255, 206, 0, 0, 0, 0]
    u = LibUsb.__new__(LibUsb)
    u.dev, u.err = Fake(), OSError
    p = b"\0" + bytes(range(65, 95)) + b"\x55"
    u.send(p)
    assert u.status() == 206
    assert Fake.sent == [(2, b"\xa6" + p[:31] + b"\xa6\x55"), (2, b"\xa0")]
