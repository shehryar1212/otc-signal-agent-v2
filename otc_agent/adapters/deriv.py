"""Deriv public market data: official, documented, no login.

Docs: https://developers.deriv.com/docs/  Endpoint: /trading/v1/options/ws/public
This adapter only reads. It has no code path that can place a trade.

Deriv's API terms limit caching of feed data to 24 hours, so prices stay in memory and
the database copy of entry/exit prices is erased after that (prices_storable = False).
"""
from __future__ import annotations

import asyncio
import itertools
import json
import re
import time

import websockets

from ..models import ClockEstimate, Contract, Instrument, Rule, Tick, Tier
from .base import FatalFeedError, FeedError, MarketDataAdapter


class DerivError(FeedError):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


def seconds(text: str) -> float | None:
    """'15m' -> 900. Tick-count durations ('5t') and '0' have no length in seconds."""
    m = re.fullmatch(r"(\d+)([smhd])", str(text))
    return int(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m[2]] if m else None


class DerivClient:
    """Minimal request/response plus tick stream over one WebSocket."""

    def __init__(self, url: str, timeout: float = 10):
        self.url, self.timeout = url, timeout
        self.ids, self.pending = itertools.count(1), {}
        self.ticks: asyncio.Queue = asyncio.Queue()

    async def __aenter__(self):
        self.ws = await websockets.connect(self.url, open_timeout=self.timeout, ping_interval=20,
                                           ping_timeout=20, max_size=2 ** 24)
        self.reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *_):
        self.reader.cancel()
        await self.ws.close()

    async def _read(self):
        err: Exception = FeedError("connection closed by server")
        try:
            async for raw in self.ws:
                wall, mono = time.time(), time.monotonic()
                msg = json.loads(raw)
                fut = self.pending.pop(msg.get("req_id"), None)
                if fut and not fut.done():
                    fut.set_result((msg, wall))
                if msg.get("msg_type") == "tick" and msg.get("tick"):
                    self.ticks.put_nowait((msg["tick"], wall, mono))
        except asyncio.CancelledError:
            err = FeedError("closed")
        except Exception as e:
            err = FeedError(f"{type(e).__name__}: {e}")
        for f in self.pending.values():
            if not f.done():
                f.set_exception(err)
        self.pending.clear()
        self.ticks.put_nowait(err)

    async def call(self, **req) -> dict:
        return (await self.call_timed(**req))[0]

    async def call_timed(self, **req):
        rid = next(self.ids)
        fut = self.pending[rid] = asyncio.get_running_loop().create_future()
        sent = time.time()
        await self.ws.send(json.dumps({**req, "req_id": rid}))
        msg, recv = await asyncio.wait_for(fut, self.timeout)
        if e := msg.get("error"):
            raise DerivError(e.get("code", "Error"), e.get("message", ""))
        return msg, sent, recv


class DerivAdapter(MarketDataAdapter):
    name = "deriv"
    prices_storable = False

    def _client(self):
        return DerivClient(self.s.deriv_url)

    async def instruments(self):
        """Only symbols the API itself lists are returned."""
        async with self._client() as c:
            rows = (await c.call(active_symbols="brief"))["active_symbols"]
            found = {r["underlying_symbol"]: r for r in rows}
            self.discovered = found
            out = []
            for sym in filter(None, map(str.strip, self.s.deriv_symbols.split(","))):
                r = found.get(sym)
                if not r:
                    continue
                forex = r["market"] == "forex"
                pip = f"{r['pip_size']:.10f}".rstrip("0")
                out.append(Instrument(
                    f"deriv:{sym}", r["underlying_symbol_name"], Tier.FOREX if forex else Tier.BROKER_LIVE,
                    "Deriv public API", sym, len(pip.split(".")[1]),
                    is_open=bool(r["exchange_is_open"]) and not r["is_trading_suspended"],
                    min_duration_s=await self._min_duration(c, sym),
                    note="Ordinary forex. This is not an OTC price." if forex
                    else "Deriv synthetic index, live 24/7. Not a currency pair."))
            return out

    async def _min_duration(self, c, sym):
        try:
            av = (await c.call(contracts_for=sym))["contracts_for"]["available"]
        except DerivError:
            return None
        d = [seconds(a["min_contract_duration"]) for a in av if a["contract_type"] == "CALL"]
        return min((x for x in d if x), default=None)

    async def contract(self, inst, expiry_s):
        """Broker rules apply only if Deriv quotes this exact duration right now."""
        try:
            async with self._client() as c:
                p = (await c.call(proposal=1, amount=self.s.stake, basis="stake", contract_type="CALL",
                                  currency="USD", duration=int(expiry_s), duration_unit="s",
                                  underlying_symbol=inst.symbol))["proposal"]
            return Contract(Rule.BROKER, float(p["payout"]) / float(p["ask_price"]) - 1, "LOSS",
                            f"Deriv Rise/Fall terms quoted live: {p['longcode']}")
        except Exception as e:
            base = await super().contract(inst, expiry_s)
            base.note += f". Deriv does not offer this duration now ({e})"
            return base

    async def history(self, inst):
        ts, px, end = [], [], "latest"
        async with self._client() as c:
            while len(ts) < self.s.deriv_history_ticks:
                h = (await c.call(ticks_history=inst.symbol, end=end, count=5000, style="ticks"))["history"]
                t, p = h["times"], h["prices"]
                if ts:
                    k = next((i for i, v in enumerate(t) if v >= ts[0]), len(t))
                    t, p = t[:k], p[:k]
                if not t:
                    break
                ts, px = [float(v) for v in t] + ts, [float(v) for v in p] + px
                end = str(int(ts[0]))
        return ts, px

    async def _sync_clock(self, c):
        est = ClockEstimate()
        for _ in range(9):
            msg, sent, recv = await c.call_timed(time=1)
            est.add(sent, recv, int(msg["time"]))
            await asyncio.sleep(0.12)
        self.clock = est

    async def _session(self, inst):
        async with self._client() as c:
            await self._sync_clock(c)
            try:
                await c.call(ticks=inst.symbol, subscribe=1)
            except DerivError as e:
                if e.code in ("InvalidSymbol", "OfferingsInvalidSymbol"):
                    raise FatalFeedError(f"Deriv has no such symbol ({e})") from e
                raise
            while True:
                item = await c.ticks.get()
                if isinstance(item, Exception):
                    raise item
                t, wall, mono = item
                yield Tick(float(t["epoch"]), float(t["quote"]), wall, mono)
