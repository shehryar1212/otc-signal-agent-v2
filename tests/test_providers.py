"""OTC providers against local servers that speak the documented protocols. All prices here are invented."""
import asyncio
import json
import time
from email.utils import formatdate

import pytest
import uvicorn
import websockets
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from otc_agent import cli
from otc_agent.adapters.otcharts import OTChartsAdapter, bars_to_points, pick_offset
from otc_agent.adapters.quotc import QuotcAdapter
from otc_agent.backtest import build_runs
from otc_agent.engine import Agent
from otc_agent.models import Rule, Tier
from tests.conftest import until


class MockOTCharts:
    AHEAD = 7200            # Pocket Option stamps run two hours ahead of UTC

    def __init__(self):
        self.streams, self.payout, self.opened, self.stop_after, self.event = 1, 92, 0, None, None
        self.requests, self.max_page, self.paging = [], 1500, True
        self.app = app = FastAPI()

        @app.middleware("http")
        async def auth(req: Request, call_next):
            self.requests.append(str(req.url.path) + "?" + str(req.url.query))
            if req.headers.get("authorization") != "Bearer good":
                r = JSONResponse({"error": "send a key as: Authorization: Bearer otc_live_..."}, 401)
            else:
                r = await call_next(req)
            r.headers["date"] = formatdate(int(time.time()), usegmt=True)
            return r

        @app.get("/v1/usage")
        async def usage():
            return {"plan": "lite", "planName": "Lite", "requests": {"used": 1, "quota": 7000},
                    "streams": {"open": 0, "limit": self.streams}}

        @app.get("/v1/symbols")
        async def symbols(venue: str):
            return {"venue": venue, "symbols": [
                {"symbol": s, "name": s, "payout": self.payout, "isOtc": True, "open": None}
                for s in ("EURUSD_otc", "USDBRL_otc", "GBPUSD_otc")]}

        @app.get("/v1/candles")
        async def candles(venue: str, symbol: str, tf: int, limit: int, before: int | None = None):
            if before and not self.paging:
                return JSONResponse({"error": "paging back is part of the paid tiers"}, 403)
            end = before or (int(time.time() + self.AHEAD) // tf + 1) * tf
            n = min(limit, self.max_page)
            return {"candles": [self.bar(t, tf) for t in range(end - n * tf, end, tf)]}

        @app.get("/v1/stream")
        async def stream(venue: str, symbol: str):
            self.opened += 1

            async def gen():
                yield 'event: connected\ndata: {"symbols":["%s"]}\n\n: keepalive\n\n' % symbol
                if self.event:
                    yield f'event: {self.event}\ndata: {{"reason":"x"}}\n\n'
                n = 0
                while True:
                    t = time.time()
                    yield "event: tick\ndata: " + json.dumps(
                        {"symbol": symbol, "time": int(t + self.AHEAD), "price": self.price(t), "volume": 0}) + "\n\n"
                    n += 1
                    if self.stop_after and n >= self.stop_after:
                        self.stop_after = None
                        return
                    await asyncio.sleep(0.4)
            return StreamingResponse(gen(), media_type="text/event-stream")

    @staticmethod
    def price(t):
        return round(1 + 0.0001 * (t % 100000) + 0.00005 * (int(t) % 7), 6)

    def bar(self, stamp, tf):
        p = [self.price(stamp - self.AHEAD + k) for k in range(tf)]
        return {"time": stamp, "open": p[0], "high": max(p), "low": min(p), "close": p[-1]}


@pytest.fixture
async def otcharts():
    m = MockOTCharts()
    srv = uvicorn.Server(uvicorn.Config(m.app, host="127.0.0.1", port=0, log_level="critical", date_header=False, lifespan="off",
                                        timeout_graceful_shutdown=0))
    t = asyncio.create_task(srv.serve())
    await until(lambda: srv.started)
    m.url = f"http://127.0.0.1:{srv.servers[0].sockets[0].getsockname()[1]}"
    yield m
    srv.should_exit = srv.force_exit = True
    await t


@pytest.fixture
def otc_settings(settings, otcharts):
    return settings.model_copy(update={"otcharts_key": "good", "otcharts_url": otcharts.url, "otcharts_history_bars": 300,
                                       "stale_after_s": 3.0, "instrument": "otc:EURUSD"})


def test_stamp_clock_detection():
    now = 1_800_000_000
    assert pick_offset(now + 7200, now, 7200) == 7200 and pick_offset(now - 2, now, 7200) == 0
    assert pick_offset(now + 10800, now, 7200) == 10800
    assert pick_offset(now - 1800, now, 7200) is None                   # an old price, not another time zone


def test_bars_rebuild_exactly_and_hide_high_and_low_from_settlement():
    bars = [{"time": 1000 + 5 * i, "open": 10 + i, "high": 90 + i, "low": 1, "close": 11 + i} for i in range(60)]
    ts, px = bars_to_points(bars, 5, 0, 1e12)
    assert ts == sorted(ts)
    run = build_runs(ts, px, 5)[0]
    assert all((c.open, c.high, c.low, c.close) == (10 + i, 90 + i, 1, 11 + i) for i, c in enumerate(run, 1))
    inside = [p for t, p in zip(ts, px) if t % 5 > 0.0025]
    assert not {90 + i for i in range(60)} & {p for p in inside if p >= 90} and 1 not in inside


async def test_lists_only_offered_pairs_and_unlocks_them(otc_settings):
    e, b = await OTChartsAdapter(otc_settings).instruments()
    assert (e.id, b.id) == ("otc:EURUSD", "otc:USDBRL") and e.available and e.requested
    assert e.tier is Tier.OTC_RELAY and "Pocket Option" in e.name and "not affiliated" in e.note


async def test_plan_without_stream_stays_locked_with_reason(otc_settings, otcharts):
    otcharts.streams = 0
    a = Agent(otc_settings)
    await a.refresh_catalog()
    assert not a.catalog["otc:EURUSD"][0].available
    with pytest.raises(PermissionError, match="Lite plan"):
        await a.switch("otc:EURUSD")
    await a.notifier.stop()


async def test_payout_comes_from_the_broker_quote(otc_settings, otcharts):
    a = OTChartsAdapter(otc_settings)
    i = (await a.instruments())[0]
    k = await a.contract(i, 15)
    assert k.payout == 0.92 and k.tie == "REFUND" and k.rule is Rule.SIMULATED
    otcharts.payout = None                                              # free plan
    assert (await a.contract(i, 15)).payout == otc_settings.sim_payout


async def test_history_pages_back_and_is_in_real_time(otc_settings, otcharts):
    a = OTChartsAdapter(otc_settings.model_copy(update={"otcharts_history_bars": 700}))
    otcharts.max_page = 300
    ts, px = await a.history((await a.instruments())[0])
    assert len(ts) >= 5 * 690 and ts == sorted(ts) and -6 < ts[-1] - time.time() < 1    # two-hour shift removed
    runs = build_runs(ts, px, 5)
    assert len(runs) == 1 and len(runs[0]) >= 690                       # no hole between pages
    otcharts.paging = False
    assert 5 * 290 <= len((await a.history((await a.instruments())[0]))[0]) <= 5 * 300   # keeps what the plan allows


async def test_bad_key_is_final_and_never_shown(otc_settings):
    a, st = OTChartsAdapter(otc_settings.model_copy(update={"otcharts_key": "SECRETKEY"})), []
    from otc_agent.models import Instrument
    await asyncio.wait_for(a.run(Instrument("otc:EURUSD", "x", Tier.OTC_RELAY, "x", "EURUSD_otc"), print,
                                 lambda s, d: st.append((s, d))), 5)
    assert st[-1][0] == "UNAVAILABLE" and "refused the key" in st[-1][1] and "SECRET" not in str(st)


@pytest.mark.parametrize("event", ["replaced", "closed"])
async def test_stream_events_that_must_stop_signals(otc_settings, otcharts, event):
    otcharts.event = event
    a, st = OTChartsAdapter(otc_settings), []
    i = (await a.instruments())[0]
    await asyncio.wait_for(a.run(i, lambda t: None, lambda s, d: st.append(s)), 10)
    assert st[-1] == "UNAVAILABLE" and otcharts.opened == 1


async def test_stream_reconnects(otc_settings, otcharts):
    otcharts.stop_after = 3
    a, ticks, st = OTChartsAdapter(otc_settings), [], []
    i = (await a.instruments())[0]
    t = asyncio.create_task(a.run(i, ticks.append, lambda s, d: st.append(s)))
    await until(lambda: len(ticks) >= 6, 20)
    t.cancel()
    assert st == ["CONNECTING", "CONNECTED", "DISCONNECTED", "CONNECTING", "CONNECTED"] and otcharts.opened == 2
    assert all(abs(k.ts - k.recv) < 1.5 for k in ticks)                  # two-hour shift removed


async def test_agent_end_to_end_on_broker_otc_prices(otc_settings, otcharts, always_up):
    """Requested pair, live stream, signal, entry and settlement at the broker's payout."""
    s = otc_settings.model_copy(update={"strategy": "always", "db_url": otc_settings.db_url})
    a = Agent(s)
    await a.start()
    try:
        assert a.inst.id == "otc:EURUSD" and a.inst.tier is Tier.OTC_RELAY
        await until(lambda: a.store.signals() and a.store.signals()[0]["status"] == "WIN", 45)
        r = a.store.signals()[0]
        assert r["tier"] == "BROKER_OTC_RELAY" and r["source"] == "Pocket Option via OTCharts" and r["pnl"] == 9.2
        assert abs(r["entry_at"] - time.time()) < 30                    # real time, not broker time
        assert a.state()["clock_uncertainty_ms"] < 500
        await until(lambda: a.store.replays(), 10)
        assert a.store.replays()[0]["config"]["price_resolution_s"] == 5
    finally:
        await a.stop()


# ---- QUOTC ----

@pytest.fixture
async def quotc():
    class M:
        connections, drop = 0, False
    m = M()

    async def handler(ws):
        m.connections += 1
        q = json.loads(await ws.recv())
        if q.get("token") != "qtc_good" or q.get("protocol") != 2:
            return await ws.close(1008, "denied")
        await ws.send(json.dumps({"type": "auth_ok", "expiresAt": 1795683600,
                                  "symbols": [{"symbol": "EURUSD", "label": "EUR/USD", "digits": 5}]}))

        async def ticks():
            n = 0
            while True:
                n += 1
                for sym in ("USDJPY", "EURUSD"):
                    await ws.send(json.dumps({"symbol": sym, "value": 1.1 + n / 1e5, "ts": int(time.time() * 1000)}))
                if m.drop and n == 5:
                    m.drop = False
                    return await ws.close(1012)
                await asyncio.sleep(0.3)
        t = asyncio.create_task(ticks())
        try:
            async for raw in ws:
                q = json.loads(raw)
                if q["type"] == "ping":
                    await ws.send(json.dumps({"type": "pong", "timestamp": q["timestamp"]}))
        except websockets.ConnectionClosed:
            pass
        finally:
            t.cancel()
    async with websockets.serve(handler, "127.0.0.1", 0) as srv:
        m.url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
        yield m


async def test_quotc_streams_and_reconnects(settings, quotc):
    quotc.drop = True
    a = QuotcAdapter(settings.model_copy(update={"quotc_key": "qtc_good", "quotc_url": quotc.url}))
    i, = await a.instruments()
    assert i.id == "quotc:EURUSD" and i.tier is Tier.OTC_INDEPENDENT and "No broker" in i.note
    ticks, st = [], []
    t = asyncio.create_task(a.run(i, ticks.append, lambda s, d: st.append(s)))
    await until(lambda: quotc.connections == 3 and len(ticks) > 8)      # 1 for the list, 2 streams
    t.cancel()
    assert all(1.1 < k.price < 1.2 for k in ticks) and st.count("CONNECTED") == 2
    assert abs(a.clock.offset) < 0.2 and a.clock.uncertainty < 0.2


async def test_quotc_refused_key_does_not_loop(settings, quotc):
    from otc_agent.models import Instrument
    a, st = QuotcAdapter(settings.model_copy(update={"quotc_key": "bad", "quotc_url": quotc.url})), []
    await asyncio.wait_for(a.run(Instrument("quotc:EURUSD", "x", Tier.OTC_INDEPENDENT, "x", "EURUSD"), print,
                                 lambda s, d: st.append(s)), 5)
    assert st[-1] == "UNAVAILABLE" and quotc.connections == 1


async def test_provider_check_command(otc_settings, quotc, tmp_path, capsys):
    s = otc_settings.model_copy(update={"quotc_key": "bad", "quotc_url": quotc.url})
    out = await cli.providers(s, 2, out=str(tmp_path / "p.json"))
    r = {x["provider"]: x for x in out}
    e = r["otcharts"]["instruments"][0]
    assert e["live"] and e["changing"] and e["payout"] == 0.92 and e["stamp_offset_s"] == 7200 and e["per_second"] > 1
    assert "refused the key" in r["quotc"]["error"] and "LIVE" in capsys.readouterr().out
    assert "good" not in (tmp_path / "p.json").read_text()              # the key is never written


def test_same_pair_from_another_broker_is_never_mixed():
    from otc_agent.store import Store
    from tests.test_store_notify import row
    s = Store("sqlite://")
    sid = s.start_session("A")
    s.add(**row(sid, instrument="otc:EURUSD", source="Pocket Option via OTCharts"))
    s.add(**row(sid, instrument="otc:EURUSD", source="Quotex via OTCharts"))
    assert len(s.training_rows("otc:EURUSD", "mean_reversion", 5, 23, "Quotex via OTCharts")) == 1
    assert len(s.training_rows("otc:EURUSD", "mean_reversion", 5, 23)) == 2
