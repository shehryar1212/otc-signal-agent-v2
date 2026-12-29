"""Tick validation and OHLC construction."""
from __future__ import annotations

import math
from collections import Counter, deque

from .models import Candle, Tick


class TickValidator:
    """Classifies ticks: ok, late, duplicate, invalid."""

    def __init__(self, max_future_s: float = 5.0):
        self.max_future_s = max_future_s
        self.reset()

    def reset(self):
        self.last: Tick | None = None
        self.recent: deque = deque(maxlen=64)
        self.counts: Counter = Counter()

    def check(self, t: Tick, server_now: float | None = None) -> str:
        r = self._classify(t, server_now)
        self.counts[r] += 1
        if r in ("ok", "late"):
            self.recent.append((t.ts, t.price))
        if r == "ok":
            self.last = t
        return r

    def _classify(self, t, now):
        if not (math.isfinite(t.price) and math.isfinite(t.ts)) or t.price <= 0 or t.ts <= 0:
            return "invalid"
        if now is not None and t.ts > now + self.max_future_s:
            return "invalid"
        if (t.ts, t.price) in self.recent:
            return "duplicate"
        if self.last and t.ts < self.last.ts:
            return "late"
        return "ok"


class CandleEngine:
    """Builds candles for one interval. Bucket = floor(ts / interval) * interval.

    * A bucket closes when a tick lands in a later bucket, or on flush() once the
      server clock passes its end plus a grace period.
    * Ticks for an already closed bucket are counted and dropped, so a closed
      candle never changes (no repainting).
    * Up to max_flat_fill empty buckets are filled with flat, flagged candles while the
      feed is healthy. Longer holes, or mark_gap(), start a new segment.
    """

    def __init__(self, interval: int, grace: float = 0.6, max_flat_fill: int = 3, keep: int = 400):
        self.interval, self.grace, self.max_flat_fill = interval, grace, max_flat_fill
        self.closed: deque[Candle] = deque(maxlen=keep)
        self.forming: Candle | None = None
        self.segment = 0
        self.next_start: float | None = None    # first bucket not yet closed
        self.late = 0
        self._last_ts = -math.inf
        self._broken = True                     # the first candle is always partial

    def bucket(self, ts: float) -> float:
        return math.floor(ts / self.interval) * self.interval

    def on_tick(self, ts: float, price: float) -> list[Candle]:
        b, out = self.bucket(ts), []
        if self.next_start is not None and b < self.next_start:
            self.late += 1
            return out
        f = self.forming
        if f and b < f.start:
            self.late += 1
            return out
        if f and b > f.start:
            out.append(self._close())
            f = None
        if f is None:
            out += self._bridge(b)
            self.forming = Candle(b, self.interval, price, price, price, price, 1,
                                  complete=not self._broken, segment=self.segment)
            self._broken = False
            self._last_ts = ts
            return out
        f.high, f.low, f.ticks = max(f.high, price), min(f.low, price), f.ticks + 1
        if ts >= self._last_ts:                 # an out-of-order tick must not set the close
            f.close, self._last_ts = price, ts
        return out

    def flush(self, now: float) -> list[Candle]:
        if self.forming and now >= self.forming.end + self.grace:
            return [self._close()]
        return []

    def mark_gap(self) -> None:
        """Feed was interrupted: the forming candle is unusable and history is not contiguous."""
        if self.forming:
            self.forming.complete = False
        self.segment += 1
        self._broken = True

    def run(self) -> list[Candle]:
        """Latest contiguous run of complete candles, oldest first."""
        out = []
        for c in reversed(self.closed):
            if not c.complete or c.segment != self.segment:
                break
            out.append(c)
        return out[::-1]

    def _close(self) -> Candle:
        c, self.forming = self.forming, None
        self.closed.append(c)
        self.next_start = c.end
        return c

    def _bridge(self, b: float) -> list[Candle]:
        if self.next_start is None or b <= self.next_start or not self.closed:
            return []
        missing = round((b - self.next_start) / self.interval)
        if self._broken:
            return []
        if missing > self.max_flat_fill:
            self.segment += 1                   # tick itself starts this bucket late: treat as partial
            self._broken = True
            return []
        p, out = self.closed[-1].close, []
        for k in range(missing):
            c = Candle(self.next_start, self.interval, p, p, p, p, 0, True, True, self.segment)
            self.closed.append(c)
            self.next_start = c.end
            out.append(c)
        return out
