"""End-to-end behaviour of the live agent on a scripted feed (real clocks, no mocks of time)."""
import asyncio
import time

import httpx
import pytest

from otc_agent.api import create_app
from otc_agent.engine import Agent
from otc_agent.models import ClockEstimate, Tick
from tests.conftest import ScriptedAdapter, until

pytestmark = pytest.mark.usefixtures("always_up")


@pytest.fixture
async def make_agent(settings):
    made = []

    async def go(**kw):
        s = settings.model_copy(update={"strategy": "always"} | kw)
        ad = ScriptedAdapter(s)
        a = Agent(s, adapters=[ad])
        await a.refresh_catalog()
        await a.start()
        await until(lambda: "test:X" in a.catalog)
        if not a.inst:
            await a.switch("test:X")
        made.append(a)
        return a, ad
    yield go
    for a in made:
        await a.stop()


async def wait_status(a, *st, timeout=16):
    return await until(lambda: a.active and a.active["status"] in st and a.active, timeout)


async def test_full_cycle_win(make_agent):
    a, _ = await make_agent()
    sig = await wait_status(a, "PENDING")
    assert sig["entry_at"] == sig["signal_ts"] + 4 and sig["expiry_at"] == sig["entry_at"] + 2
    await wait_status(a, "ALERTED")
    left = a.active_mono - time.monotonic()
    assert 2.7 < left <= 3.0                             # three-second warning
    await until(lambda: a.active is None)
    r = a.store.signals()[0]
    assert r["status"] == "WIN" and r["pnl"] == 8.0 and r["entry_price"] < r["exit_price"]
    assert 0 <= r["alert_late_ms"] < 250 and r["probability"] is None
    p = a.store.performance(a.session_id)
    assert p["wins"] == 1 and p["pnl"] == 8.0


async def test_entry_price_just_before_the_timer_is_kept(make_agent):
    """Feeds stamped in whole seconds can deliver the entry price a moment before the local timer fires."""
    a, ad = await make_agent()
    await wait_status(a, "ALERTED")
    a._settle_on(Tick(a.active["entry_at"], 1.0, time.time(), time.monotonic()))
    assert a.active["entry_price"] == 1.0
    await until(lambda: a.active is None, 10)
    r = a.store.signals()[0]
    assert r["status"] == "WIN" and r["entry_price"] == 1.0 and ad.reconnects == 0


async def test_stale_feed_cancels_then_recovers(make_agent):
    a, ad = await make_agent()
    await wait_status(a, "PENDING")
    ad.mode = "stall"
    await until(lambda: a.stale, 4)
    r = a.store.signals()[0]
    assert r["status"] == "CANCELLED" and a.active is None and not a.state()["fresh"]
    n = len(a.store.signals())
    await asyncio.sleep(1.5)
    assert len(a.store.signals()) == n                   # nothing is issued on dead data
    ad.mode = "ok"
    await until(lambda: a.state()["fresh"], 8)
    await until(lambda: "Warming up" in a.last_eval, 14)  # must rebuild clean candles first


async def test_disconnect_cancels_and_reconnects(make_agent):
    a, ad = await make_agent()
    await wait_status(a, "PENDING")
    ad.mode = "disconnect"
    await until(lambda: ad.sessions == 2 and a.state()["fresh"], 6)
    assert a.store.signals()[0]["status"] == "CANCELLED" and ad.reconnects == 1


async def test_interruption_at_expiry_is_void_not_guessed(make_agent):
    a, ad = await make_agent(expiry_s=3.0)
    await wait_status(a, "ENTERED")
    await until(lambda: a.active.get("entry_price") is not None, 3)
    ad.mode = "stall"
    await until(lambda: a.active is None, 10)
    r = a.store.signals()[0]
    assert r["status"] == "VOID" and r["pnl"] is None


async def test_price_jump_cancels(make_agent):
    a, ad = await make_agent()
    await wait_status(a, "PENDING")
    ad.mode = "jump"
    await until(lambda: a.active is None, 3)
    assert "moved too far" in a.store.signals()[0]["status_reason"]


async def test_uncertain_clock_suppresses_alert(make_agent):
    a, ad = await make_agent()
    await wait_status(a, "PENDING")
    ad.clock = ClockEstimate(lo=-1.0, hi=1.0, samples=1)
    await until(lambda: a.active is None, 6)
    assert a.store.signals()[0]["status"] == "SUPPRESSED" and a.state()["timing_warning"]


async def test_blocked_loop_suppresses_late_alert(make_agent):
    a, _ = await make_agent()
    await wait_status(a, "PENDING")
    await until(lambda: a.active_mono - time.monotonic() < 3.2, 5)
    time.sleep(0.8)                                      # simulate an overloaded computer
    await until(lambda: a.active is None, 6)
    r = a.store.signals()[0]
    assert r["status"] == "SUPPRESSED" and "late" in r["status_reason"]


async def test_requested_otc_pairs_stay_locked(make_agent):
    a, _ = await make_agent()
    for i in ("otc:EURUSD", "otc:USDBRL"):
        with pytest.raises(PermissionError):
            await a.switch(i)
    assert a.inst.id == "test:X"                         # no silent substitution


async def test_recalibrates_from_paper_results(make_agent):
    a, _ = await make_agent(recalibrate_every=1)
    n0 = a.model.n
    await until(lambda: a.store.signals() and a.store.signals()[0]["status"] == "WIN", 20)
    await until(lambda: getattr(a.model, "live_n", 0) >= 1, 5)
    assert a.model.n >= max(1, n0)


async def test_http_api(settings):
    s = settings.model_copy(update={"strategy": "always"})
    a = Agent(s, adapters=[ScriptedAdapter(s)])
    app = create_app(s, a)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t") as c:
            assert "OTC Signal Agent" in (await c.get("/")).text
            ids = {i["id"]: i for i in (await c.get("/api/instruments")).json()["items"]}
            assert not ids["otc:EURUSD"]["available"] and ids["otc:USDBRL"]["requested"]
            assert (await c.post("/api/instrument", json={"id": "otc:EURUSD"})).status_code == 409
            assert (await c.post("/api/instrument", json={"id": "nope"})).status_code == 404
            assert (await c.post("/api/instrument", json={"id": "test:Y"})).status_code == 200
            assert (await c.get("/api/state")).json()["instrument"]["id"] == "test:Y"
            for u in ("candles?interval=15", "signals", "performance", "leaderboard", "model", "strategies"):
                assert (await c.get("/api/" + u)).status_code == 200, u
            assert (await c.get("/api/candles?interval=7")).status_code == 400
            assert (await c.post("/api/session", json={"profile": ""})).status_code == 422
            assert (await c.post("/api/session", json={"profile": "Sara"})).json()["id"] == 2
