"""OTCharts: broker OTC prices (Pocket Option, Quotex, IQ Option, BinoDex) with an API key.

Docs: https://otcharts.com/api   Needs no broker login, password or session ID.
OTCharts is an unaffiliated relay, not the broker, so everything from here is labelled BROKER_OTC_RELAY.
This adapter only reads. It has no code path that can place a trade.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from email.utils import parsedate_to_datetime

import httpx

from ..models import ClockEstimate, Contract, Instrument, Rule, Tick, Tier
from .base import FatalFeedError, FeedError, MarketDataAdapter

log = logging.getLogger("otc.otcharts")

VENUES = {     # venue: (broker, symbol format, seconds its stamps run ahead of UTC)
    "otc": ("Pocket Option", "{a}{b}_otc", 7200),
    "quotex": ("Quotex", "{a}{b}_otc", 0),
    "iq": ("IQ Option", "{a}{b}-OTC", 0),
    "binodex": ("BinoDex", "{a}/{b}-OTC", 0),
}
PAIRS = {"EURUSD": ("EUR", "USD"), "USDBRL": ("USD", "BRL")}
OFFSETS = (0, 7200, 10800)          # stamp offsets a tick may have; anything else is an old or bad stamp


def pick_offset(stamp: float, now: float, default: float, tolerance: float = 60) -> float | None:
    """Which clock is this stamp on? None when it fits none of them."""
    best = min({default, *OFFSETS}, key=lambda o: abs(stamp - o - now))
    return best if abs(stamp - best - now) <= tolerance else None


def bars_to_points(bars: list[dict], tf: int, offset: float, now: float) -> tuple[list[float], list[float]]:
    """Turn bars into prices without inventing order inside a bar.

    High and low are placed at the bar's start so candles rebuild exactly; the open is then restored
    and the close sits at the bar's end. A price needed mid-bar is therefore the known open or the
    known close, never the high or low.
    """
    ts, px = [], []
    for b in bars:
        s = b["time"] - offset
        end = min(s + tf - 0.001, now)
        if end <= s + 0.003:
            continue
        ts += [s, s + 0.001, s + 0.002, s + 0.003, end]
        px += [b["open"], b["high"], b["low"], b["open"], b["close"]]
    return ts, [float(p) for p in px]


class OTChartsAdapter(MarketDataAdapter):
    name = "otcharts"

    def __init__(self, settings, transport=None):
        super().__init__(settings)
        if settings.otcharts_venue not in VENUES:
            raise ValueError(f"otcharts_venue must be one of {sorted(VENUES)}")
        self.venue = settings.otcharts_venue
        self.broker, self.fmt, self.ahead = VENUES[self.venue]
        self.transport = transport
        self.plan: dict = {}
        self.stamp_offset: float | None = None

    @property
    def history_resolution_s(self):
        return float(self.s.candle_seconds)

    def _client(self, timeout=15.0):
        return httpx.AsyncClient(base_url=self.s.otcharts_url.rstrip("/"), timeout=timeout, transport=self.transport,
                                 headers={"Authorization": f"Bearer {self.s.otcharts_key}",
                                          "User-Agent": "otc-signal-agent"})

    @staticmethod
    def _refuse(status: int, body: bytes | str):
        try:
            why = json.loads(body).get("error", "")
        except Exception:
            why = ""
        why = str(why)[:160]
        if status in (400, 401, 402, 403, 404):       # fails the same way every time, so do not retry
            hint = {401: "OTCharts refused the key", 402: "No OTCharts data plan",
                    403: "Your OTCharts plan does not include this"}.get(status, "OTCharts refused the request")
            raise FatalFeedError(f"{hint}. {why}".strip())
        raise FeedError(f"OTCharts HTTP {status}. {why}".strip())

    async def _get(self, c, path, **params) -> dict:
        r = await c.get(path, params=params)
        if r.status_code != 200:
            self._refuse(r.status_code, r.content)
        return r.json()

    def _symbol(self, pair: str) -> str:
        a, b = PAIRS[pair]
        return self.fmt.format(a=a, b=b)

    async def _listing(self, c) -> dict[str, dict]:
        return {r["symbol"]: r for r in (await self._get(c, "/v1/symbols", venue=self.venue))["symbols"]}

    async def instruments(self):
        """Only pairs the venue lists right now. Without a streaming plan they stay locked for live use."""
        async with self._client() as c:
            self.plan = await self._get(c, "/v1/usage")
            listed = await self._listing(c)
        live = int((self.plan.get("streams") or {}).get("limit") or 0) > 0
        out = []
        for pair, (a, b) in PAIRS.items():
            r = listed.get(self._symbol(pair))
            if not r:
                continue
            note = (f"{self.broker}'s OTC price, relayed by OTCharts, which is not affiliated with the broker. "
                    "Compare it with your broker's screen before relying on it.")
            if not live:
                note = ("This OTCharts plan has no live stream. Saved replays work; live signals need the Lite plan "
                        "or higher.")
            out.append(Instrument(f"otc:{pair}", f"{a}/{b} OTC ({self.broker})", Tier.OTC_RELAY,
                                  f"{self.broker} via OTCharts", r["symbol"], 5, available=live, note=note,
                                  is_open=r.get("open") is not False, requested=True))
        return out

    async def contract(self, inst, expiry_s):
        base = await super().contract(inst, expiry_s)
        try:
            async with self._client() as c:
                pay = (await self._listing(c)).get(inst.symbol, {}).get("payout")
        except Exception as e:
            base.note += f". Payout could not be read ({type(e).__name__})"
            return base
        if not pay:
            base.note += ". The provider sent no payout for this pair"
            return base
        return Contract(Rule.SIMULATED, float(pay) / 100, "REFUND",
                        f"Payout {float(pay):.0f}% quoted by {self.broker} through OTCharts. Equal prices are refunded. "
                        "Order delay is not modelled")

    async def history(self, inst):
        tf, want = self.s.candle_seconds, self.s.otcharts_history_bars
        bars: dict[int, dict] = {}
        async with self._client(30) as c:
            before = None
            while len(bars) < want:
                q = {"venue": self.venue, "symbol": inst.symbol, "tf": tf, "limit": min(5000, want - len(bars))}
                if before is not None:
                    q["before"] = before
                try:
                    page = await self._get(c, "/v1/candles", **q)
                except (FatalFeedError, FeedError, httpx.HTTPError) as e:
                    if not bars:
                        raise
                    log.warning("history stops at %d bars: %s", len(bars), e)
                    break
                new = [b for b in page.get("candles", []) if before is None or b["time"] < before]
                if not new:
                    break
                bars.update({int(b["time"]): b for b in new})
                before = min(int(b["time"]) for b in new)
                if page.get("exhausted"):
                    break
        rows = [bars[t] for t in sorted(bars)]
        if not rows:
            return [], []
        now = self.server_now()
        last = rows[-1]["time"]
        off = self.stamp_offset
        if off is None:
            off = pick_offset(last, now, self.ahead, tolerance=900)
        return bars_to_points(rows, tf, self.ahead if off is None else off, now)

    async def _sync_clock(self, c):
        """The free usage call returns the server's time to the second. Several narrow it down."""
        est = ClockEstimate()
        for _ in range(9):
            sent = time.time()
            r = await c.get("/v1/usage")
            recv = time.time()
            if r.status_code != 200:
                self._refuse(r.status_code, r.content)
            if d := r.headers.get("date"):
                est.add(sent, recv, int(parsedate_to_datetime(d).timestamp()))
            await asyncio.sleep(0.12)
        self.clock = est

    async def _session(self, inst):
        # Time limits: 45 s without a byte means a dead line (the server sends a comment every 20 s).
        async with self._client(httpx.Timeout(15, read=45)) as c:
            await self._sync_clock(c)
            self.stamp_offset = None
            async with c.stream("GET", "/v1/stream", params={"venue": self.venue, "symbol": inst.symbol},
                                headers={"Accept": "text/event-stream"}) as r:
                if r.status_code != 200:
                    self._refuse(r.status_code, await r.aread())
                event = "message"
                async for line in r.aiter_lines():
                    wall, mono = time.time(), time.monotonic()
                    line = line.strip()
                    if not line:
                        event = "message"
                    elif line.startswith("event:"):
                        event = line[6:].strip() or "message"
                    elif line.startswith("data:"):
                        try:
                            d = json.loads(line[5:])
                        except ValueError:
                            continue
                        if not isinstance(d, dict):
                            continue
                        if event == "replaced":
                            raise FatalFeedError("Another program is using this OTCharts key's live stream")
                        if event == "closed":
                            raise FatalFeedError(f"{self.broker} has closed this pair for trading right now")
                        t = self._tick(d, inst.symbol, wall, mono)
                        if t:
                            yield t

    def _tick(self, d, symbol, wall, mono) -> Tick | None:
        if d.get("price") is None or d.get("time") is None or d.get("symbol", symbol) != symbol:
            return None
        stamp = float(d["time"])
        if self.stamp_offset is None:       # decided by the first current price of each connection
            self.stamp_offset = pick_offset(stamp, wall + self.clock.offset, self.ahead)
            if self.stamp_offset is None:
                return None
        return Tick(stamp - self.stamp_offset, float(d["price"]), wall, mono)
