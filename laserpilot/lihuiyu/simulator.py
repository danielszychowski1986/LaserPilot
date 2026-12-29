"""Symulator płytki Lihuiyu: paczki z sumą kontrolną, bufor, stany i ruch w czasie rzeczywistym."""
from __future__ import annotations

import threading
import time
from collections import deque

from ..core.job import LinkError
from ..i18n import tr
from .codes import MIL, RUN, Decoder, accel, crc

FAST = 138.0                             # szybki przejazd, na każdą oś [mm/s]
ROOM = 24                                # tyle paczek mieści bufor płytki


class LihuiyuSim:
    def __init__(self, bed=(300.0, 200.0), board="M2", speedup=1.0, start=(60.0, 40.0)):
        self.m = self                                    # ten sam sposób dostępu, co w innych symulatorach
        self.bed, self.speedup = bed, speedup
        self.d = Decoder(board, self._add, self._turn, self._zero)
        self.d.x, self.d.y = (round(v / MIL) for v in start)     # po włączeniu głowica stoi gdziekolwiek
        self.at = [float(self.d.x), float(self.d.y)]
        self.queue: deque[bytes] = deque()
        self.plan: deque[list] = deque()                 # [x0, y0, x1, y1, laser, prędkość, czas, minęło]
        self.trace: list[tuple] = []                     # wypalone odcinki [µm od zera maszyny]
        self.packets: list[bytes] = []
        self.jobs_done = self.homes = self.lost = self.cut_short = 0
        self.burned_still = 0.0                          # laser włączony na postoju [s]
        self.reach = [0.0, 0.0, 0.0, 0.0]                # najdalsze położenia razem z rozbiegiem [mm]
        self.level: bytes = b""                          # moc ustawiona rozkazem AT1 (M3 Nano)
        self.fail_next = 0                               # tyle kolejnych paczek odrzucić błędem sumy
        self.power = True
        self.paused = self.bad = self.homing = False
        self._cv, self._run = threading.Condition(), True
        self._thread = threading.Thread(target=self._loop, name="symulator M2", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------ strona USB
    def send(self, p: bytes) -> None:
        with self._cv:
            body = p[1:31]
            self.bad = len(p) != 32 or p[0] != 0 or p[31] != crc(body) or self.fail_next > 0
            self.fail_next = max(0, self.fail_next - 1)
            if self.bad:
                return
            self.packets.append(body)
            if body.startswith(b"AT1"):
                self.level = body[3:5]
            elif body.startswith(b"PN"):
                self.paused = not self.paused
            else:
                if body.startswith(b"I"):                # wykonuje się od razu i kasuje wszystko, co czekało
                    if self.plan or self.queue:
                        self.cut_short += 1
                    self.queue.clear()
                    self.plan.clear()
                    self.paused = self.homing = False
                    self.d.x, self.d.y = round(self.at[0]), round(self.at[1])
                    self.d.reset()
                if len(self.queue) >= ROOM:
                    self.lost += 1
                    return
                self.queue.append(body)
            self._cv.notify()

    def status(self) -> int:
        with self._cv:
            if not self.power:
                return 239
            if self.bad:
                self.bad = False
                return 207
            if len(self.queue) >= ROOM - 1:
                return 238
            return 236 if self.d.finished and not self.plan and not self.queue and not self.paused else 206

    def stop(self) -> None:
        with self._cv:
            self._run = False
            self._cv.notify()
        self._thread.join(2)

    # ------------------------------------------------------------ ruch
    @property
    def pos(self) -> dict:
        return {"x": round(self.at[0] * MIL * 1000), "y": round(self.at[1] * MIL * 1000)}

    @property
    def moving(self) -> bool:
        return bool(self.plan) or self.homing

    def _add(self, x0, y0, x1, y1, laser, v) -> None:
        dx, dy = abs(x1 - x0) * MIL, abs(y1 - y0) * MIL
        t = max(dx, dy) * (1.0 if not (dx and dy) else 2 ** 0.5) / v if v > 0 else max(dx, dy) / FAST
        self.plan.append([x0, y0, x1, y1, laser, v, t, 0.0])

    def _turn(self, x, y, v, horizontal, back) -> None:
        run = RUN[accel(v, True, horizontal)] * (-1 if back else 1)
        far = (x + run, y) if horizontal else (x, y + run)
        self._seen(*far)
        self.plan.append([x, y, x, y, False, v, 2 * abs(run) * MIL / max(v, 0.1), 0.0])

    def _seen(self, x, y) -> None:
        x, y, r = x * MIL, y * MIL, self.reach
        self.reach = [min(r[0], x), min(r[1], y), max(r[2], x), max(r[3], y)]

    def _zero(self) -> None:
        self.homing = True
        self.homes += 1
        self.plan.append([*self.at, 0, 0, False, 0.0, max(*self.at, 1.0) * MIL / FAST + 0.2, 0.0])

    def _loop(self) -> None:
        last = time.monotonic()
        while self._run:
            with self._cv:
                self._cv.wait(0.002)
                now = time.monotonic()
                budget, last = (now - last) * self.speedup, now
                while not self.paused:
                    while self.queue and len(self.plan) < 64:
                        done = self.d.finished
                        self.d.packet(self.queue.popleft())
                        self.jobs_done += self.d.finished and not done
                    if not self.plan:
                        if self.d.compact and self.d.laser:
                            self.burned_still += budget
                        break
                    if budget <= 0:
                        break
                    budget = self._step(budget)

    def _step(self, budget: float) -> float:
        b = self.plan[0]
        x0, y0, x1, y1, laser, _, t, was = b
        b[7] = min(t, was + budget)
        u = b[7] / t if t > 0 else 1.0
        self.at = [x0 + (x1 - x0) * u, y0 + (y1 - y0) * u]
        if b[7] < t:
            return 0.0
        self.plan.popleft()
        self._seen(x1, y1)
        self.homing = self.homing and bool(self.plan)
        if laser and len(self.trace) < 400_000:
            self.trace.append(tuple(round(q * MIL * 1000) for q in (x0, y0, x1, y1)))
        return budget - (t - was)


class SimTransport:
    name = tr("symulator")

    def __init__(self, sim: LihuiyuSim):
        self.sim, self.broken = sim, False

    def send(self, packet: bytes) -> None:
        if self.broken:
            raise LinkError("USB")
        self.sim.send(packet)

    def status(self) -> int:
        if self.broken:
            raise LinkError("USB")
        return self.sim.status()

    def close(self) -> None:
        pass
