import asyncio
import time

import httpx

from otc_agent.config import Settings
from otc_agent.notify import Notifier, message
from otc_agent.store import Store
from tests.conftest import until


def row(sid, status="WIN", pnl=8.0, **kw):
    t = time.time()
    return dict(session_id=sid, instrument="sim:EURUSD", instrument_name="EUR/USD OTC-style", tier="SIMULATED",
                source="s", strategy="mean_reversion", interval=5, direction=1, signal_ts=t, entry_at=t + 8,
                expiry_at=t + 23, status=status, probability=None, confidence_note="Insufficient evidence",
                reasons=["r1"], features=[0] * 10, rule="SIMULATED_RULE", payout=0.8, stake=10,
                signal_price=1.0, entry_price=1.0, exit_price=1.1, pnl=pnl if status in ("WIN", "LOSS", "TIE") else None) | kw


def test_performance_counts():
    s = Store("sqlite://")
    sid = s.start_session("A")
    for st, p in [("WIN", 8), ("WIN", 8), ("LOSS", -10), ("TIE", 0), ("CANCELLED", None), ("VOID", None), ("LOSS", -10), ("LOSS", -10)]:
        s.add(**row(sid, st, p))
    p = s.performance(sid)
    assert (p["total"], p["wins"], p["losses"], p["ties"], p["cancelled"], p["void"]) == (8, 2, 3, 1, 1, 1)
    assert p["pnl"] == -14 and p["win_rate"] == 0.4 and p["streak"] == -3 and p["best_streak"] == 2
    assert p["max_drawdown"] == 30 and "SIMULATED" in p["pnl_type"]


def test_leaderboard_rules():
    s = Store("sqlite://")
    a, b, c = (s.start_session(n) for n in ("Steady", "Lucky", "StillRunning"))
    for i in range(100):
        s.add(**row(a, "WIN" if i % 10 < 7 else "LOSS"))
        s.add(**row(c, "WIN"))
    for _ in range(5):
        s.add(**row(b, "WIN"))
        s.add(**row(a, "WIN", rule="BROKER_CONTRACT_RULE", tier="BROKER_LIVE"))
    s.end_session(a), s.end_session(b)
    l = s.leaderboard(30)
    assert [r["profile"] for r in l["ranked"]] == ["Steady"]                # unfinished sessions excluded
    assert {(r["profile"], r["rule"]) for r in l["not_ranked"]} == {
        ("Lucky", "SIMULATED_RULE"), ("Steady", "BROKER_CONTRACT_RULE")}    # rules never merged


def test_crash_recovery_and_price_retention(tmp_path):
    url = f"sqlite:///{tmp_path}/x.db"
    s = Store(url)
    sid = s.start_session("A")
    s.add(**row(sid, "ENTERED"))
    s.add(**row(sid, "WIN", price_expires=time.time() - 1))
    s.add(**row(sid, "WIN", price_expires=time.time() + 999))
    s = Store(url)
    assert s.purge_prices() == 1
    new, old, crashed = s.signals()
    assert crashed["status"] == "VOID"
    assert old["entry_price"] is None and old["status"] == "WIN" and new["entry_price"] == 1.0


def settings(**kw):
    return Settings(_env_file=None, telegram_token="SECRET", telegram_chat_id="42", **kw)


async def test_telegram_message_and_failure_do_not_leak_token(caplog):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200 if len(seen) == 1 else 401, json={"ok": True})
    n = Notifier(settings(), httpx.MockTransport(handler))
    n.start()
    sig = row(1) | {"id": 7}
    n.push("alert", sig, time.monotonic() + 3, data_age_ms=400, seconds_left=3.0)
    n.push("signal", sig)
    await until(lambda: n.sent + n.failed == 2)
    body = seen[0].content.decode()
    for part in ("#7", "SIMULATED PRICES", "UP / BUY", "Entry:", "Countdown: 3.0s", "Insufficient evidence", "Why: r1", "0.4s ago"):
        assert part in body, part
    assert str(seen[0].url) == "https://api.telegram.org/botSECRET/sendMessage"
    assert n.last_error == "HTTPStatusError 401" and "SECRET" not in caplog.text + str(n.summary())
    await n.stop()


async def test_expired_entry_alert_is_dropped():
    n = Notifier(settings(), httpx.MockTransport(lambda r: httpx.Response(200)))
    n.push("alert", row(1) | {"id": 1}, time.monotonic() - 0.1)
    n.start()
    await until(lambda: n.failed == 1)
    assert n.sent == 0
    await n.stop()


def test_labels():
    assert "NOT OTC" in message("signal", row(1) | {"id": 1, "tier": "FOREX_NOT_OTC"})
    assert "62% (calibrated)" in message("signal", row(1) | {"id": 1, "probability": 0.62})
