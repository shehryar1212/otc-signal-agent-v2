import asyncio

import pytest

from otc_agent.adapters.deriv import DerivAdapter, seconds
from otc_agent.config import Settings
from otc_agent.models import ClockEstimate, Instrument, Rule, Tier
from tests.conftest import until


def adapter(mock, **kw):
    return DerivAdapter(Settings(_env_file=None, deriv_url=mock.url, backoff_base_s=0.1,
                                 deriv_symbols="frxEURUSD,R_100,frxUSDBRL", **kw))


def test_duration_parsing():
    assert [seconds(x) for x in ("15m", "15s", "1d", "5t", "0")] == [900, 15, 86400, None, None]


async def test_discovery_reports_only_listed_symbols(mock_deriv):
    items = {i.id: i for i in await adapter(mock_deriv).instruments()}
    assert set(items) == {"deriv:frxEURUSD", "deriv:R_100"}         # USD/BRL is not listed, so never offered
    e, r = items["deriv:frxEURUSD"], items["deriv:R_100"]
    assert e.tier is Tier.FOREX and "not an OTC" in e.note and not e.is_open and e.digits == 5
    assert e.min_duration_s == 900 and r.min_duration_s == 15 and r.tier is Tier.BROKER_LIVE


async def test_contract_terms(mock_deriv):
    a = adapter(mock_deriv)
    e, r = await a.instruments()
    k = await a.contract(r, 15)
    assert k.rule is Rule.BROKER and k.tie == "LOSS" and abs(k.payout - 0.887) < 1e-9
    k = await a.contract(e, 15)
    assert k.rule is Rule.SIMULATED and "does not offer" in k.note


async def test_history_is_contiguous(mock_deriv):
    a = adapter(mock_deriv, deriv_history_ticks=12000)
    ts, px = await a.history((await a.instruments())[1])
    assert len(ts) == len(px) >= 6000 and all(b - x == 1 for x, b in zip(ts, ts[1:]))


async def test_stream_reconnects_and_syncs_clock(mock_deriv):
    mock_deriv.drop_after, mock_deriv.clock_shift = 2, 30.0
    a = adapter(mock_deriv)
    inst = (await a.instruments())[1]
    ticks, status = [], []
    t = asyncio.create_task(a.run(inst, ticks.append, lambda s, d: status.append(s)))
    await until(lambda: len(ticks) >= 4)
    t.cancel()
    assert status == ["CONNECTING", "CONNECTED", "DISCONNECTED", "CONNECTING", "CONNECTED"]
    assert abs(a.clock.offset - 30) < 0.3 and a.clock.uncertainty < 0.3
    assert not any({"buy", "authorize", "sell"} & set(q) for q in mock_deriv.requests)


async def test_unknown_symbol_stops_instead_of_looping(mock_deriv):
    a, status = adapter(mock_deriv), []
    bad = Instrument("deriv:frxUSDBRL", "USD/BRL", Tier.FOREX, "d", "frxUSDBRL")
    await asyncio.wait_for(a.run(bad, print, lambda s, d: status.append(s)), 5)
    assert status[-1] == "UNAVAILABLE"


async def test_backoff_grows(monkeypatch):
    a = DerivAdapter(Settings(_env_file=None, deriv_url="ws://127.0.0.1:1", backoff_base_s=1, backoff_max_s=8))
    waits, real = [], asyncio.sleep

    async def fake(s):
        waits.append(s)
        if len(waits) == 6:
            raise asyncio.CancelledError
        await real(0)
    monkeypatch.setattr("otc_agent.adapters.base.asyncio.sleep", fake)
    monkeypatch.setattr("otc_agent.adapters.base.random.uniform", lambda *_: 1.0)
    with pytest.raises(asyncio.CancelledError):
        await a.run(Instrument("x", "x", Tier.FOREX, "d", "x"), print, lambda *_: None)
    assert waits == [1, 2, 4, 8, 8, 8]


def test_clock_estimate_narrows_below_one_second():
    c, off = ClockEstimate(), 5.37
    for i in range(9):
        sent = 1000 + i * 0.13
        c.add(sent, sent + 0.02, int(sent + 0.01 + off))
    assert abs(c.offset - off) <= c.uncertainty <= 0.1


async def test_agent_end_to_end_on_deriv_messages(mock_deriv, settings, always_up):
    """Whole agent on the broker adapter: broker contract rule, live-tier label, price retention limit."""
    from otc_agent.engine import Agent
    s = settings.model_copy(update={"strategy": "always", "instrument": "deriv:R_100", "deriv_url": mock_deriv.url,
                                    "stale_after_s": 3.0, "deriv_history_ticks": 5000})
    a = Agent(s, adapters=[DerivAdapter(s)])
    await a.start()
    try:
        assert a.inst.tier is Tier.BROKER_LIVE
        await until(lambda: a.store.signals() and a.store.signals()[0]["status"] == "WIN", 30)
        r = a.store.signals()[0]
        assert r["rule"] == "BROKER_CONTRACT_RULE" and r["pnl"] == 8.87
        assert r["price_expires"] and r["tier"] == "BROKER_LIVE"
        assert a.state()["clock_uncertainty_ms"] < 300 and a.state()["feed_delay_ms"] < 1500
        with pytest.raises(PermissionError):
            await a.switch("otc:USDBRL")
    finally:
        await a.stop()
