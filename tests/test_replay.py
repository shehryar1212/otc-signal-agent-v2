import time

import pytest

from otc_agent import cli, replay
from otc_agent.adapters.simulated import SPECS, PriceProcess
from otc_agent.engine import Agent
from otc_agent.models import Contract, Rule
from otc_agent.store import Base, ReplayData, ReplayRow, Store
from otc_agent.strategies import make
from tests.conftest import ScriptedAdapter, until

K = Contract(Rule.SIMULATED, 0.8, "REFUND")


@pytest.fixture
def built(settings):
    s = settings.model_copy(update={"entry_lead_s": 8.0, "expiry_s": 15.0})
    p = PriceProcess(SPECS["CALIB"], 7)
    ts, px = [1.7e9 + i for i in range(60_000)], [p.step() for _ in range(60_000)]
    cfg = replay.config(s, make("mean_reversion"), K)
    return lambda origin="manual", tag="sim:CALIB", **kw: replay.build(ts, px, cfg | kw, tag, "sim", "SIMULATED", origin)


def test_survives_restart_and_repeats_exactly(built, tmp_path):
    url = f"sqlite:///{tmp_path}/r.db"
    row, blob = built()
    rid, new = Store(url).save_replay(row, blob, None, 5)
    s = Store(url)                                              # a new process opening the same file
    assert new and s.replay(rid)[0]["trades"] == row["trades"] and len(row["trades"]) > 100
    r = replay.verify(s, rid)
    assert r["ok"] and "Identical" in r["note"] and s.replays()[0]["check_ok"]


def test_same_run_is_stored_once_and_a_changed_setting_is_new(built):
    s = Store("sqlite://")
    a, _ = s.save_replay(*built(), None, 5)
    assert s.save_replay(*built(), None, 5) == (a, False)
    assert s.save_replay(*built(payout=0.9), None, 5)[1]


@pytest.mark.parametrize("damage", ["price", "trades", "stats"])
def test_verify_detects_damage(built, damage):
    from sqlalchemy.orm import Session
    s = Store("sqlite://")
    row, blob = built()
    rid, _ = s.save_replay(row, blob, None, 5)
    with Session(s.engine) as x:
        if damage == "price":
            ts, px = replay.unpack(blob)
            px[500] += 0.001
            x.get(ReplayData, rid).blob = replay.pack(ts, px)[0]
        elif damage == "trades":
            x.get(ReplayRow, rid).trades = [[0, 1, "WIN", 0.8]] + row["trades"][1:]
        else:
            x.get(ReplayRow, rid).stats = row["stats"] | {"wins": row["stats"]["wins"] + 1}
        x.commit()
    r = replay.verify(s, rid)
    assert r["ok"] is False and not s.replays()[0]["check_ok"]


def test_provider_limit_erases_prices_but_keeps_results(built):
    s = Store("sqlite://")
    rid, _ = s.save_replay(*built(), time.time() - 1, 5)
    s.purge_prices()
    assert not s.replays()[0]["rerunnable"] and s.replay(rid)[0]["trades"]
    assert replay.verify(s, rid)["ok"] is None


def test_old_automatic_runs_lose_prices_manual_ones_do_not(built):
    s = Store("sqlite://")
    m, _ = s.save_replay(*built("manual"), None, 2)
    for i in range(4):
        s.save_replay(*built("auto", f"f{i}"), None, 2)
    assert [r["rerunnable"] for r in s.replays()] == [True, True, False, False, True] and s.replays()[-1]["id"] == m


async def test_commands(settings, capsys, tmp_path, monkeypatch):
    s = settings.model_copy(update={"entry_lead_s": 8.0, "expiry_s": 15.0})
    a = await cli.replay_run(s, "sim:EURUSD", 1, 60_000)
    assert await cli.replay_run(s, "sim:EURUSD", 1, 60_000) == a and "already saved" in capsys.readouterr().out
    assert cli.replay_verify(s, a)
    cli.replay_list(s), cli.replay_show(s, a)
    assert "check passed" in capsys.readouterr().out
    f = tmp_path / "t.csv"
    f.write_text("timestamp,price\n" + "\n".join(f"{1.7e9 + i},{1 + (i % 13) / 1e4}" for i in range(2000)))
    assert await cli.replay_run(s, str(f), 0, 0) != a
    with pytest.raises(SystemExit):
        await cli.replay_run(s, "otc:EURUSD", 0, 0)


async def test_live_agent_saves_its_replay_and_commands_do_not_disturb_it(settings):
    a = Agent(settings, adapters=[ScriptedAdapter(settings)])
    await a.start()
    try:
        await until(lambda: a.replay_id, 10)
        sid = a.store.add(**__import__("tests.test_store_notify", fromlist=["row"]).row(a.session_id, "PENDING"))
        assert cli.replay_verify(settings, a.replay_id)         # second connection to the live database
        assert next(x for x in a.store.signals() if x["id"] == sid)["status"] == "PENDING"
    finally:
        await a.stop()


def test_old_database_is_upgraded_in_place(tmp_path):
    from sqlalchemy import create_engine
    from tests.test_store_notify import row
    url = f"sqlite:///{tmp_path}/old.db"
    Base.metadata.create_all(create_engine(url), tables=[Base.metadata.tables[t] for t in ("sessions", "signals")])
    s = Store(url)
    s.add(**row(s.start_session("A")))
    assert s.replays() == [] and s.deliveries() == [] and len(Store(url).signals()) == 1
