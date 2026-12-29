import json
import time

import httpx
import numpy as np
import pytest

from otc_agent import cli, confidence
from otc_agent.confidence import ConfidenceModel, auc, bias_z, block_t, calibration_z, drift, expected_ece
from otc_agent.engine import Agent
from otc_agent.notify import Notifier
from otc_agent.store import Store
from tests.conftest import ScriptedAdapter, until
from tests.test_store_notify import row, settings as alert_settings
from tests.test_strategy_confidence import synth

R = np.random.default_rng


def test_calibration_statistics():
    r = R(1)
    p = r.uniform(.4, .8, 4000)
    y = (r.random(4000) < p).astype(int)
    assert abs(calibration_z(p, y)) < 3 and abs(bias_z(p, y)) < 3
    assert bias_z(p + .1, y) < -3 and abs(calibration_z(np.clip(p * 1.6 - .35, .01, .99), y)) > 3
    assert auc([.1, .2, .8, .9], [0, 0, 1, 1]) == 1 and auc([.5] * 4, [0, 1, 0, 1]) == .5 and auc([.5], [1]) is None
    assert 0 < expected_ece(p[:300]) < .1


def test_clustered_luck_is_not_over_counted():
    g = np.repeat(R(2).normal(.02, .1, 60), 10)             # ten identical outcomes in a row carry one outcome's evidence
    plain = g.mean() / (g.std(ddof=1) / len(g) ** .5)
    assert abs(block_t(g)) < abs(plain) / 2


def test_edge_in_newest_period_only_is_refused():
    ts, X, _, _ = synth(4000, 0, 3)
    r = R(4)
    y = r.integers(0, 2, 4000)
    y[2400:] = r.random(1600) < 1 / (1 + np.exp(-1.5 * X[2400:, 0]))
    m = ConfidenceModel.train(ts, X, y, 23)
    assert not m.ready and m.report["forward"]["good"] <= 4


def test_more_evidence_to_switch_on_than_to_stay_on():
    seen = set()
    for seed in range(60):
        d = synth(2500, 0.32, seed)[:3]
        on, keep = ConfidenceModel.train(*d, 23), ConfidenceModel.train(*d, 23, was_ready=True)
        assert not (on.ready and not keep.ready)
        seen.add((on.ready, keep.ready))
    assert (False, True) in seen


def test_training_is_repeatable():
    d = synth(3000, .8, 9)[:3]
    assert json.dumps(ConfidenceModel.train(*d, 23).summary()) == json.dumps(ConfidenceModel.train(*d, 23).summary())


def test_drift():
    r = R(5)
    p = np.full(150, .65)
    assert drift(p[:20], np.zeros(20)) is None and drift(p, r.random(150) < .65) is None
    assert "no longer match" in drift(p, r.random(150) < .45)


async def test_live_mismatch_switches_percentages_off(settings):
    a = Agent(settings, adapters=[ScriptedAdapter(settings)])
    await a.start()
    try:
        await until(lambda: a.model_state == "IDLE" and a.history_stats, 10)
        for i in range(80):
            a.store.add(**row(a.session_id, "WIN" if i % 3 == 0 else "LOSS", instrument="test:X", source="test", probability=.65))
        a.model = ConfidenceModel(ready=True, reason="ok")
        a._check_drift()
        assert not a.model.ready and "no longer match" in a.model.reason and a.model.score([0] * 10)["probability"] is None
        for _ in range(200):                                # enough later results without a percentage clear the record
            a.store.add(**row(a.session_id, "WIN", instrument="test:X", source="test"))
        a.model.ready = True
        a._check_drift()
        assert a.model.ready
    finally:
        await a.stop()


# ---- alerts ----

def service(log, tg=lambda n: httpx.Response(200, json={"ok": True, "result": {"message_id": 71}})):
    """Telegram, ntfy and a webhook in one place, answering as the real ones do."""
    stored = []

    def handler(req):
        log.append(req)
        if "api.telegram.org" in str(req.url):
            return tg(len([r for r in log if "telegram" in str(r.url)]))
        if "ntfy" in str(req.url):
            if req.method == "GET":
                return httpx.Response(200, text="\n".join(json.dumps(m) for m in stored))
            m = json.loads(req.content) | {"id": f"id{len(stored)}", "event": "message", "time": int(time.time())}
            stored.append(m)
            return httpx.Response(200, json=m)
        return httpx.Response(204)
    return httpx.MockTransport(handler)


ALL = {"ntfy_topic": "t", "webhook_url": "https://hook.test/x"}


async def test_one_failing_channel_does_not_stop_the_others():
    log, rows = [], []
    n = Notifier(alert_settings(**ALL), service(log, lambda k: httpx.Response(403, json={"description": "bot was blocked by the user"})),
                 lambda **k: rows.append(k))
    got = {r.channel: r for r in await n.deliver("Title\nBody", "alert", {"id": 5})}
    assert not got["telegram"].ok and "blocked by the user" in got["telegram"].error and got["telegram"].tries == 1
    assert got["ntfy"].ok and got["ntfy"].receipt == "message id0" and got["webhook"].receipt == "HTTP 204"
    assert {r["signal_id"] for r in rows} == {5} and "SECRET" not in str(rows)
    with pytest.raises(httpx.HTTPStatusError):
        await n.send("x")
    await n.stop()


async def test_busy_service_is_retried_but_never_past_the_entry_time():
    def busy_once(k):
        return httpx.Response(429, json={"parameters": {"retry_after": 0.2}}) if k == 1 else \
            httpx.Response(200, json={"result": {"message_id": 9}})
    n = Notifier(alert_settings(), service([], busy_once))
    r, = await n.deliver("x")
    assert r.ok and r.tries == 2 and r.receipt == "message 9"
    n2 = Notifier(alert_settings(), service([], lambda k: httpx.Response(429, json={"parameters": {"retry_after": 5}})))
    r, = await n2.deliver("x", "alert", None, time.monotonic() + 2)
    assert not r.ok and r.tries == 1 and r.latency_ms < 500
    await n.stop(), await n2.stop()


async def test_unanswered_request_is_not_sent_twice():
    calls = []

    def hang(req):
        calls.append(1)
        raise httpx.ReadTimeout("no answer")
    n = Notifier(alert_settings(), httpx.MockTransport(hang))
    r, = await n.deliver("x")
    assert not r.ok and len(calls) == 1
    await n.stop()


async def test_command_checks_the_message_is_really_there(settings, capsys):
    n = Notifier(alert_settings(ntfy_topic="t"), service([]))
    assert await cli.test_alert(settings, notifier=n)
    out = capsys.readouterr().out
    assert "message 71" in out and "read back from the server" in out and "SECRET" not in out


async def test_telegram_button_confirms_a_person_saw_it():
    code, calls = {}, []

    def tg(req):
        m, b = req.url.path.rsplit("/", 1)[-1], json.loads(req.content)
        calls.append((m, b))
        if m == "sendMessage":
            code["v"] = b["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            return httpx.Response(200, json={"result": {"message_id": 1}})
        if m == "getUpdates" and "offset" not in b:
            return httpx.Response(200, json={"result": [{"update_id": 4, "callback_query": {"id": "q", "data": "other"}}]})
        if m == "getUpdates" and b["offset"] == 5:
            return httpx.Response(200, json={"result": [{"update_id": 5, "callback_query": {"id": "q2", "data": code["v"]}}]})
        return httpx.Response(200, json={"result": True})
    n = Notifier(alert_settings(), httpx.MockTransport(tg))
    assert await n.telegram_confirm(5) is not None
    assert [m for m, _ in calls][-2:] == ["answerCallbackQuery", "getUpdates"]
    await n.stop()


async def test_chat_id_finder(capsys):
    def tg(req):
        if req.url.path.endswith("getMe"):
            return httpx.Response(200, json={"result": {"username": "my_bot"}})
        return httpx.Response(200, json={"result": [{"update_id": 1, "message": {"chat": {"id": -100, "title": "Signals"}}}]})
    assert await cli.telegram_setup(alert_settings(), 5, httpx.MockTransport(tg)) == -100
    assert "OTC_TELEGRAM_CHAT_ID=-100" in capsys.readouterr().out


async def test_agent_logs_every_delivery_and_api_shows_it(settings, always_up):
    from otc_agent.api import create_app
    s = settings.model_copy(update={"strategy": "always", "ntfy_topic": "t"})
    n = Notifier(s, service([]))
    a = Agent(s, notifier=n, adapters=[ScriptedAdapter(s)])
    app = create_app(s, a)
    async with app.router.lifespan_context(app):
        await until(lambda: {"signal", "alert", "result"} <= {d["kind"] for d in a.store.deliveries()}, 25)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t") as c:
            d = (await c.get("/api/deliveries")).json()
            assert all(x["ok"] and x["receipt"].startswith("message id") for x in d) and d[0]["signal_id"]
            t = (await c.post("/api/test-alert", json={"send": True})).json()
            assert t[0]["channel"] == "ntfy" and t[0]["ok"]
            await until(lambda: a.store.replays(), 5)
            r = (await c.get("/api/replays")).json()[0]
            assert "trades" not in r and (await c.get(f"/api/replays/{r['id']}")).json()["trades"] is not None
            assert (await c.post(f"/api/replays/{r['id']}/verify")).json()["ok"] is True
            assert (await c.get("/api/replays/999")).status_code == 404
            assert (await c.post("/api/replays/999/verify")).status_code == 404
            assert "evidence_needed" in confidence.ConfidenceModel.train(*synth(2000, .5)[:3]).summary()["report"]
