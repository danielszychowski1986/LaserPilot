"""Symulator płytki z GRBL 1.1h: bufor 128 bajtów, kolejka 15 ruchów, alarmy, tryb lasera.

Pilnuje też błędów, które na prawdziwej maszynie byłyby groźne: przepełnienia bufora (overflow) i lasera
świecącego na postoju (burned_still).
"""
from __future__ import annotations

import math
import re
import threading
import time
from collections import deque

RX, PLAN = 128, 15
_WORD = re.compile(r"([A-Z])([-+]?(?:\d+\.?\d*|\.\d+))")


class GrblSim:
    def __init__(self, bed=(400.0, 400.0), speedup=1.0, homing=True, laser=True, negative=False, wco=(0.0, 0.0, 0.0)):
        self.m = self                    # ten sam układ co SimServer Ruidy (używa go kamera symulowana)
        self.bed, self.speedup, self.negative = bed, speedup, negative
        self.settings = {0: 10, 1: 25, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0, 10: 1, 11: 0.01, 12: 0.002, 13: 0, 20: 0, 21: 0,
                         22: int(homing), 23: 3, 24: 300, 25: 3000, 26: 250, 27: 1, 30: 1000, 31: 0, 32: int(laser),
                         100: 80, 101: 80, 102: 80, 110: 30000, 111: 30000, 112: 600, 120: 2000, 121: 2000, 122: 50,
                         130: bed[0], 131: bed[1], 132: 50}
        self.trace: list[tuple] = []     # wypalone odcinki: x0, y0, x1, y1 [µm od rogu stołu]
        self.power: list[float] = []     # moc S każdego z nich
        self.z_at: list[float] = []      # wysokość osi Z każdego z nich [mm]
        self.moves: list[tuple] = []     # wszystkie ruchy: x0, y0, x1, y1, S, prędkość mm/min [mm]
        self.lines: list[str] = []
        self.overflow, self.burned_still, self.jobs_done, self.air = False, 0.0, 0, ""
        self.mpos, self.g54 = [0.0, 0.0, 0.0], list(wco)
        self.state = "Alarm" if homing else "Idle"
        self.fail_line = 0               # test: na tej linii zgłoś alarm krańcówki
        self._cv = threading.Condition()
        self._rx, self._tx = bytearray(), bytearray()
        self._reset_modal()
        self._reports, self._run = 0, True
        self._say("\r\nGrbl 1.1h ['$' for help]")
        if homing:
            self._say("[MSG:'$H'|'$X' to unlock]")
        threading.Thread(target=self._loop, name="grbl-sim", daemon=True).start()

    # -------------------------------------------------------- łącze
    def write(self, data: bytes) -> None:
        with self._cv:
            for b in data:
                if b == 0x3F:
                    if self.state != "Home":
                        self._report()
                elif b == 0x21:
                    if self.state in ("Run", "Idle"):
                        self.state = "Hold:0"
                    elif self.state == "Jog":
                        self._cancel()
                elif b == 0x7E:
                    if self.state.startswith("Hold"):
                        self.state = "Run" if self.plan else "Idle"
                elif b == 0x18:
                    self._reset()
                elif b == 0x85:
                    if self.state == "Jog":
                        self._cancel()
                elif b < 0x80 and b != 0x0D:
                    self._rx.append(b)
                    self.overflow |= len(self._rx) > RX
            self._cv.notify_all()

    def read(self, timeout: float) -> bytes:
        with self._cv:
            self._cv.wait_for(lambda: self._tx or not self._run, timeout)
            a = bytes(self._tx)
            self._tx.clear()
            return a

    def stop(self) -> None:
        with self._cv:
            self._run = False
            self._cv.notify_all()

    # -------------------------------------------------------- stan
    @property
    def pos(self) -> dict:
        """Położenie od przedniego lewego rogu stołu [µm]."""
        c = self._corner()
        return {"x": (self.mpos[0] - c[0]) * 1000, "y": (self.mpos[1] - c[1]) * 1000}

    @property
    def moving(self) -> bool:
        return self.state in ("Run", "Jog", "Home")

    def _corner(self):
        if self.negative:
            return -self.bed[0], -self.bed[1]
        return self.g54[0], self.g54[1]

    def _reset_modal(self):
        self.plan: deque = deque()
        self.motion, self.abs, self.inch, self.f, self.s, self.spin = 0, True, False, 0.0, 0.0, 5
        self.g92 = [0.0, 0.0, 0.0]
        self.target = list(self.mpos)

    def _say(self, s: str) -> None:
        self._tx += (s + "\r\n").encode()

    def _wco(self):
        return [a + b for a, b in zip(self.g54, self.g92)]

    def _report(self):
        f = ",".join(f"{v:.3f}" for v in self.mpos)
        t = f"<{self.state}|MPos:{f}|FS:{self.f:.0f},{self.s:.0f}"
        if self._reports % 10 == 0:
            t += "|WCO:" + ",".join(f"{v:.3f}" for v in self._wco())
        self._reports += 1
        self._say(t + ">")

    def _reset(self):
        lost = self.state in ("Run", "Jog", "Home")
        if lost:
            self._say("ALARM:6" if self.state == "Home" else "ALARM:3")
        self.state = "Alarm" if lost or self.state == "Alarm" else "Idle"
        self._rx.clear()
        self._reset_modal()
        self._say("\r\nGrbl 1.1h ['$' for help]")

    def _cancel(self):
        self.plan.clear()
        self.target = list(self.mpos)
        self.state = "Idle"

    def _alarm(self, n: int):
        self.plan.clear()
        self.state = "Alarm"
        self.spin = 5
        self._rx.clear()
        self.target = list(self.mpos)
        self._say(f"ALARM:{n}")

    # -------------------------------------------------------- praca
    def _loop(self):
        last = time.monotonic()
        while self._run:
            with self._cv:
                self._cv.wait(0.002)
                now = time.monotonic()
                budget, last = (now - last) * self.speedup, now
                hot = self.spin == 3 and self.s > 0 and self.motion != 0 and not self.plan
                if hot and not self.state.startswith("Hold"):
                    self.burned_still += budget
                while True:
                    self._feed()
                    if not self.plan or self.state not in ("Run", "Jog") or budget <= 0:
                        break
                    budget = self._move(budget)
                if self.state in ("Run", "Jog") and not self.plan:
                    self.state = "Idle"

    def _move(self, budget: float) -> float:
        b = self.plan[0]
        a, e, v, s = b["from"], b["to"], b["v"], b["s"]
        T = b["t"] if b["t"] is not None else math.dist(a, e) / v
        b["done"] = min(T, b["done"] + budget)
        u = b["done"] / T if T > 0 else 1.0
        self.mpos = [p + (q - p) * u for p, q in zip(a, e)]
        if b["done"] < T:
            return 0.0
        self.plan.popleft()
        used = budget if T <= 0 else 0.0
        if b["t"] is None:
            c = self._corner()
            self.moves.append((a[0] - c[0], a[1] - c[1], e[0] - c[0], e[1] - c[1], s, v * 60))
            if s > 0 and len(self.trace) < 100_000:
                self.trace.append(tuple(round((q - k) * 1000) for q, k in zip((a[0], a[1], e[0], e[1]), c * 2)))
                self.power.append(s)
                self.z_at.append(a[2])
        elif s > 0:
            self.burned_still += T
        b["done"] = 0.0
        return max(0.0, budget - T) if T > 0 else used

    def _feed(self):
        """Przyjmuje linie, dopóki jest miejsce w kolejce ruchów."""
        while b"\n" in self._rx and not self.state.startswith("Hold") and self.state != "Home":
            raw = self._rx[:self._rx.index(b"\n")].decode("ascii", "replace")
            t = re.sub(r"\(.*?\)|;.*|\s", "", raw).upper()
            sync = re.search(r"M\d|G4P|\$[^J]|G92|S(?!.*[XY])", t) if t else None
            if self.plan and (sync or len(self.plan) >= PLAN):
                return
            del self._rx[:len(raw) + 1]
            if t:
                self.lines.append(t)
            r = "error:11" if len(raw) > 79 else self._exec(t)
            if r:
                self._say(r)
            if self.fail_line and len(self.lines) >= self.fail_line:
                self.fail_line = 0
                self._alarm(1)

    def _exec(self, t: str) -> str:
        if not t:
            return "ok"
        if t.startswith("$"):
            return self._dollar(t)
        if self.state in ("Alarm", "Jog"):
            return "error:9"
        return self._gcode(t)

    def _dollar(self, t: str) -> str:
        if t.startswith("$J="):
            if self.state not in ("Idle", "Jog"):
                return "error:9" if self.state == "Alarm" else "error:8"
            return self._gcode(t[3:], jog=True)
        if self.state not in ("Idle", "Alarm"):
            return "error:8"
        if t == "$$":
            for k, v in self.settings.items():
                self._say(f"${k}={v:.3f}" if isinstance(v, float) or k >= 100 else f"${k}={v}")
        elif t == "$I":
            self._say("[VER:1.1h.20190825:]")
            self._say(f"[OPT:V,{PLAN},{RX}]")
        elif t == "$X":
            if self.state == "Alarm":
                self.state = "Idle"
                self._say("[MSG:Caution: Unlocked]")
        elif t == "$H":
            if not self.settings[22]:
                return "error:5"
            self.state = "Home"
            threading.Thread(target=self._home, daemon=True).start()
            return ""
        elif m := re.fullmatch(r"\$(\d+)=([-\d.]+)", t):
            if int(m[1]) not in self.settings:
                return "error:3"
            self.settings[int(m[1])] = float(m[2])
        else:
            return "error:3"
        return "ok"

    def _home(self):
        end = time.monotonic() + 1.0 / self.speedup
        while time.monotonic() < end:
            time.sleep(0.005)
            if self.state != "Home":     # reset w trakcie
                return
        with self._cv:
            if self.state == "Home":
                self.mpos = [-self.bed[0] + 1, -self.bed[1] + 1, 0.0] if self.negative else [0.0, 0.0, 0.0]
                self.target, self.state = list(self.mpos), "Idle"
                self._say("ok")

    def _gcode(self, t: str, jog=False) -> str:
        if _WORD.sub("", t):
            return "error:1"
        w = [(a, float(b)) for a, b in _WORD.findall(t)]
        one = {}
        for a, v in w:
            if a not in "GM":
                if a in one:
                    return "error:25"
                one[a] = v
        g, m = [v for a, v in w if a == "G"], [v for a, v in w if a == "M"]
        if any(a not in "GMXYZFSPIJ" for a, _ in w) or any(v not in (3, 4, 5, 7, 8, 9, 2, 30) for v in m):
            return "error:20"
        if any(v not in (0, 1, 4, 17, 20, 21, 40, 49, 54, 90, 91, 92, 92.1, 94) for v in g):
            return "error:20"
        if 7 in m:
            return "error:20"            # mgła wymaga osobnej kompilacji
        inch, ab = 20 in g or self.inch and 21 not in g, 91 not in g and (self.abs or 90 in g)
        if jog:
            if m or "S" in one or "F" not in one or not any(a in one for a in "XYZ"):
                return "error:16"
        else:
            self.inch, self.abs = inch, ab
        k = 25.4 if inch else 1.0
        if 92 in g:
            self.g92 = [self.target[i] - self.g54[i] - one[a] * k if a in one else self.g92[i]
                        for i, a in enumerate("XYZ")]
            return "ok"
        if 92.1 in g:
            self.g92 = [0.0, 0.0, 0.0]
            return "ok"
        for v in m:
            if v in (3, 4, 5):
                self.spin = int(v)
            elif v in (8, 9):
                self.air = f"M{v:g}"
            elif v in (2, 30):
                self.spin, self.motion, self.abs = 5, 1, True
                self.jobs_done += 1
        if "S" in one:
            self.s = one["S"]
        f = one.get("F", 0) * k if jog else self.f
        if not jog and "F" in one:
            f = self.f = one["F"] * k
        if 4 in g:
            s = self.s if self.spin == 3 and self.motion else 0.0
            self._push(list(self.target), 1.0, s, one.get("P", 0.0))
            return "ok"
        if not jog:
            self.motion = 0 if 0 in g else 1 if 1 in g else self.motion
        if not any(a in one for a in "XYZ"):
            return "ok"
        wco = self._wco()
        to = [(one[a] * k + (wco[i] if ab else self.target[i])) if a in one else self.target[i]
              for i, a in enumerate("XYZ")]
        rapid = not jog and self.motion == 0
        if not rapid and f <= 0:
            return "error:22"
        if self.settings[20]:
            lo = (-self.bed[0], -self.bed[1]) if self.negative else (0.0, 0.0)
            if any(not lo[i] - 0.001 <= to[i] <= lo[i] + self.bed[i] + 0.001 for i in (0, 1)):
                if jog:
                    return "error:15"
                self._alarm(2)
                return ""
        # bez trybu lasera przejazd G0 nie wyłącza wiązki
        lit = not jog and self.spin != 5 and (self.motion == 1 or not self.settings[32])
        d = max(1e-9, math.dist(self.target, to))
        lim = min(self.settings[110 + i] * d / abs(to[i] - self.target[i]) for i in range(3)
                  if abs(to[i] - self.target[i]) > 1e-9) if d > 1e-6 else 1e9
        self._push(to, (lim if rapid else min(f, lim)) / 60, self.s if lit else 0.0, None, jog)
        return "ok"

    def _push(self, to, v, s, t, jog=False):
        if t is None and math.dist(self.target, to) < 1e-6:
            return
        self.plan.append({"from": self.target, "to": to, "v": v, "s": s, "t": t, "done": 0.0})
        self.target = to
        if self.state == "Idle":
            self.state = "Jog" if jog else "Run"


class SimTransport:
    """Łącze do symulatora w tym samym programie."""
    boots, name = True, "symulator"

    def __init__(self, sim: GrblSim):
        self.sim = sim

    def write(self, data: bytes) -> None:
        self.sim.write(data)

    def read(self, timeout: float) -> bytes:
        return self.sim.read(timeout)

    def close(self) -> None:
        pass
