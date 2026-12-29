"""Generated prices. Always labelled SIMULATED.

sim:EURUSD and sim:USDBRL are driftless random walks with changing volatility. No strategy
can have an edge on them, so an honest win rate is about 50% and the confidence engine
should refuse to show a percentage.

sim:CALIB deliberately contains a mean-reverting pattern. It exists only to prove that the
confidence engine finds and calibrates an edge when one is really there.
"""
from __future__ import annotations

import asyncio
import math
import random
import time
from dataclasses import dataclass

from ..models import ClockEstimate, Instrument, Tick, Tier
from .base import FeedError, MarketDataAdapter


@dataclass
class Spec:
    base: float
    vol: float            # random-walk volatility per sqrt(second), in price units
    digits: int
    ou_sd: float = 0.0    # planted mean-reverting component
    ou_half_life: float = 12.0
    high_mult: float = 1.8


SPECS = {
    "EURUSD": Spec(1.08500, 0.000018, 5),
    "USDBRL": Spec(5.4000, 0.00013, 5),
    "CALIB": Spec(1.0000, 0.000010, 5, ou_sd=0.00020, ou_half_life=40, high_mult=1),
}


class PriceProcess:
    def __init__(self, spec: Spec, seed=None):
        self.sp, self.rng = spec, random.Random(seed)
        self.walk, self.ou, self.high_vol = spec.base, 0.0, False

    def step(self, dt: float = 1.0) -> float:
        g, sp = self.rng.gauss, self.sp
        if self.rng.random() < dt / 600:
            self.high_vol = not self.high_vol
        self.walk += g(0, sp.vol * math.sqrt(dt) * (sp.high_mult if self.high_vol else 1.0))
        self.walk = max(self.walk, sp.base * 0.2)
        if sp.ou_sd:
            d = 0.5 ** (dt / sp.ou_half_life)
            self.ou = self.ou * d + g(0, sp.ou_sd * math.sqrt(1 - d * d))
        return round(self.walk + self.ou, sp.digits)


class SimulatedAdapter(MarketDataAdapter):
    name = "simulator"

    def __init__(self, settings, seed=None, tick_s: float = 1.0):
        super().__init__(settings)
        self.clock = ClockEstimate.exact()
        self.seed, self.tick_s = seed, tick_s
        self.proc: dict[str, PriceProcess] = {}
        self._fault: str | None = None
        self._busy = False

    async def instruments(self):
        t, src = Tier.SIMULATED, "Built-in simulator"
        return [
            Instrument("sim:EURUSD", "EUR/USD OTC-style", t, src, "EURUSD", 5,
                       note="Generated random-walk prices. Not a broker feed."),
            Instrument("sim:USDBRL", "USD/BRL OTC-style", t, src, "USDBRL", 5,
                       note="Generated random-walk prices. Not a broker feed."),
            Instrument("sim:CALIB", "Confidence test feed", t, src, "CALIB", 5,
                       note="Generated prices with a planted pattern, only to test the confidence engine."),
        ]

    def _proc(self, sym):
        if sym not in self.proc:
            self.proc[sym] = PriceProcess(SPECS[sym], self.seed)
        return self.proc[sym]

    async def history(self, inst):
        n = self.s.history_ticks
        if inst.symbol == "CALIB":
            n *= 2                  # its slower pattern gives fewer signals

        def gen():
            p = self._proc(inst.symbol)
            return [p.step(1.0) for _ in range(n)]
        self._busy = True                       # live ticks continue from where history ends
        try:
            px = await asyncio.to_thread(gen)
        finally:
            self._busy = False
        end = math.floor(time.time()) - 0.5
        return [end - (n - 1 - i) for i in range(n)], px

    def inject(self, fault: str) -> None:
        if fault not in ("stall", "disconnect", "duplicate", "bad_tick"):
            raise ValueError("fault must be stall, disconnect, duplicate or bad_tick")
        self._fault = fault

    async def _session(self, inst):
        p, last = self._proc(inst.symbol), None
        while True:
            dt = self.tick_s * random.uniform(0.7, 1.3)
            await asyncio.sleep(dt)
            while self._busy:
                await asyncio.sleep(0.05)
            f, self._fault = self._fault, None
            if f == "disconnect":
                raise FeedError("simulated disconnect")
            if f == "stall":
                await asyncio.sleep(self.s.stale_after_s + 3)
            now = time.time()
            if f == "duplicate" and last:
                yield Tick(last.ts, last.price, now, time.monotonic())
            if f == "bad_tick":
                yield Tick(now, float("nan"), now, time.monotonic())
            last = Tick(now, p.step(dt), now, time.monotonic())
            yield last
