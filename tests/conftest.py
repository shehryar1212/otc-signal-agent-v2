import asyncio
import json
import time

import pytest
import websockets

from otc_agent import strategies
from otc_agent.adapters.base import FeedError, MarketDataAdapter
from otc_agent.config import Settings
from otc_agent.models import ClockEstimate, Instrument, Tick, Tier


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, db_url=f"sqlite:///{tmp_path}/t.db", instrument="test:X", deriv_enabled=False,
                    entry_lead_s=4.0, expiry_s=2.0, stale_after_s=1.5, reconnect_after_s=4, backoff_base_s=0.2)


@pytest.fixture
def always_up(monkeypatch):
    """A strategy that always says UP, so timing and settlement can be tested on demand."""
    import numpy as np
    monkeypatch.setitem(strategies.RULES, "always", lambda f, p: np.ones(len(f["z"])))
    monkeypatch.setitem(strategies.DEFAULTS, "always", {})


class ScriptedAdapter(MarketDataAdapter):
    """Rising price, ten ticks a second, with switchable faults."""
    name = "scripted"

    def __init__(self, settings, slope=0.0001):
        super().__init__(settings)
        self.clock, self.slope = ClockEstimate.exact(), slope
        self.mode, self.sessions, self.history_len = "ok", 0, 400

    async def instruments(self):
        return [Instrument("test:X", "Test X", Tier.SIMULATED, "test", "X"),
                Instrument("test:Y", "Test Y", Tier.SIMULATED, "test", "Y")]

    def price(self, t):
        # sawtooth on a trend, so ATR is not zero
        return round(1 + self.slope * (t % 100000) + 0.00005 * (int(t * 10) % 7), 7)

    async def history(self, inst):
        end = time.time() - 0.1
        ts = [end - i for i in range(self.history_len)][::-1]
        return ts, [self.price(t) for t in ts]

    async def _session(self, inst):
        self.sessions += 1
        while True:
            await asyncio.sleep(0.1)
            if self.mode == "disconnect":
                self.mode = "ok"
                raise FeedError("test disconnect")
            if self.mode == "stall":
                continue
            t = time.time()
            p = self.price(t) + (1 if self.mode == "jump" else 0)
            yield Tick(t, p, t, time.monotonic())


class MockDeriv:
    """Speaks the message shapes recorded from the real public endpoint on 2026-12-26.
    Prices are invented; Deriv's terms do not allow shipping recorded feed data."""

    def __init__(self):
        self.drop_after = None
        self.clock_shift = 0.0
        self.connections = 0
        self.requests = []

    async def handler(self, ws):
        self.connections += 1
        streams = []

        async def stream(sym, rid):
            n = 0
            while True:
                n += 1
                t = int(time.time() + self.clock_shift)
                await ws.send(json.dumps({
                    "echo_req": {"ticks": sym, "subscribe": 1}, "msg_type": "tick", "subscription": {"id": "abc"},
                    **({"req_id": rid} if n == 1 else {}),
                    "tick": {"ask": 100.1 + n, "bid": 99.9 + n, "epoch": t, "id": "abc", "pip_size": 2,
                             "quote": 100.0 + n, "symbol": sym}}))
                if self.drop_after and n >= self.drop_after:
                    self.drop_after = None
                    return await ws.close()
                await asyncio.sleep(1.0)
        try:
            async for raw in ws:
                q = json.loads(raw)
                self.requests.append(q)
                rid, r = q.get("req_id"), {"echo_req": q, "req_id": q.get("req_id")}
                if "time" in q:
                    r |= {"msg_type": "time", "time": int(time.time() + self.clock_shift)}
                elif "active_symbols" in q:
                    r |= {"msg_type": "active_symbols", "active_symbols": [
                        {"exchange_is_open": 0, "is_trading_suspended": 0, "market": "forex", "pip_size": 0.00001,
                         "subgroup": "none", "submarket": "major_pairs", "trade_count": 1,
                         "underlying_symbol": "frxEURUSD", "underlying_symbol_name": "EUR/USD"},
                        {"exchange_is_open": 1, "is_trading_suspended": 0, "market": "synthetic_index",
                         "pip_size": 0.01, "subgroup": "synthetics", "submarket": "random_index", "trade_count": 1,
                         "underlying_symbol": "R_100", "underlying_symbol_name": "Volatility 100 Index"}]}
                elif "contracts_for" in q:
                    d = {"frxEURUSD": ["1d", "15m"], "R_100": ["1d", "15s", "1t"]}.get(q["contracts_for"])
                    r |= {"msg_type": "contracts_for"} | ({"contracts_for": {"available": [
                        {"contract_type": "CALL", "min_contract_duration": x} for x in d]}} if d else {"error": {
                            "code": "OfferingsInvalidSymbol", "message": "There's no contract available for this symbol."}})
                elif "proposal" in q:
                    r |= {"msg_type": "proposal"}
                    if q["underlying_symbol"] == "R_100":
                        r |= {"proposal": {"ask_price": 10, "payout": 18.87, "id": "x", "spot": 100, "spot_time": 1,
                                           "date_start": 1, "longcode": "Win payout if strictly higher than entry spot."}}
                    else:
                        r |= {"error": {"code": "ContractBuyValidationError", "message": "This market is presently closed."}}
                elif "ticks_history" in q:
                    end = int(time.time()) if q["end"] == "latest" else int(q["end"])
                    first = int(time.time()) - 6000
                    t = [x for x in range(end - q["count"] + 1, end + 1) if x >= first]
                    r |= {"msg_type": "history", "history": {"times": t, "prices": [100 + (x % 9) for x in t]}, "pip_size": 2}
                elif "ticks" in q:
                    if q["ticks"] not in ("R_100", "frxEURUSD"):
                        r |= {"msg_type": "tick", "error": {"code": "InvalidSymbol", "message": "Symbol is invalid"}}
                    else:
                        streams.append(asyncio.create_task(stream(q["ticks"], rid)))
                        continue
                await ws.send(json.dumps(r))
        except websockets.ConnectionClosed:
            pass
        finally:
            for s in streams:
                s.cancel()


@pytest.fixture
async def mock_deriv():
    m = MockDeriv()
    async with websockets.serve(m.handler, "127.0.0.1", 0) as srv:
        m.url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
        yield m


async def until(cond, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if v := cond():
            return v
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met in time")
