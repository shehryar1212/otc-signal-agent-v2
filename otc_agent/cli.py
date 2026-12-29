"""Command-line tools: providers, saved replays and alert tests."""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import replay
from .strategies import make


def _err(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"[:220]


# ---- providers -------------------------------------------------------------------------------

HOW = {"otcharts": "OTC_OTCHARTS_KEY is empty. Free key at otcharts.com (saved replays only). Live signals need the Lite plan.",
       "quotc": "OTC_QUOTC_KEY is empty. Free 14-day test key at quotc.net (EUR/USD only, tied to your public IP)."}


async def measure(adapter, inst, seconds: float) -> dict:
    """Listen to the live stream and measure it."""
    ticks, states = [], []
    t = asyncio.create_task(adapter.run(inst, lambda k: ticks.append((k, adapter.server_now())), lambda s, d: states.append((s, d))))
    end = time.monotonic() + 20
    while not ticks and time.monotonic() < end and not t.done():
        await asyncio.sleep(0.05)
    if ticks:
        await asyncio.sleep(seconds)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    if not ticks:
        return {"live": False, "why": states[-1][1] if states else "no answer"}
    mono = [k.mono for k, _ in ticks]
    gaps = np.diff(mono) if len(mono) > 1 else np.array([0.0])
    return {"live": True, "prices": len(ticks), "per_second": round(len(ticks) / max(seconds, 1e-9), 2),
            "longest_gap_s": round(float(gaps.max()), 2),
            "typical_delay_ms": round(float(np.median([n - k.ts for k, n in ticks])) * 1000),
            "clock_uncertainty_ms": round(adapter.clock.uncertainty * 1000),
            "changing": len({k.price for k, _ in ticks}) > 1, "last_price": ticks[-1][0].price,
            "stamp_offset_s": getattr(adapter, "stamp_offset", None), "reconnects": adapter.reconnects}


async def providers(s, seconds: float = 30, adapters=None, out="results/providers.json") -> list[dict]:
    from .engine import Agent
    if adapters is None:
        adapters = [a for a in Agent.build_adapters(type("S", (), {"s": s})()) if a.name != "simulator"]
    report = []
    for name in sorted(HOW.keys() - {a.name for a in adapters}):
        print(f"{name}: not set up. {HOW[name]}")
        report.append({"provider": name, "configured": False})
    for a in adapters:
        row = {"provider": a.name, "configured": True, "checked": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "instruments": []}
        report.append(row)
        try:
            items = await a.instruments()
        except Exception as e:
            row["error"] = _err(e)
            print(f"{a.name}: FAILED. {row['error']}")
            continue
        if plan := getattr(a, "plan", None):
            row["plan"], row["requests"] = plan.get("planName") or plan.get("plan"), plan.get("requests")
        print(f"{a.name}: connected" + (f", plan {row['plan']}" if row.get("plan") else "") + f", {len(items)} usable instruments")
        for i in items:
            k = await a.contract(i, s.expiry_s)
            m = await measure(a, i, seconds) if i.available else {"live": False, "why": i.note}
            row["instruments"].append({"id": i.id, "name": i.name, "tier": i.tier.value, "payout": k.payout,
                                       "payout_note": k.note} | m)
            print(f"  {i.id} {i.name}: " + (f"LIVE, {m['per_second']} prices/s, longest gap {m['longest_gap_s']} s, delay "
                                           f"{m['typical_delay_ms']} ms, payout {k.payout:.0%}" if m["live"] else f"no live prices. {m['why']}"))
    if out:
        Path(out).parent.mkdir(exist_ok=True)
        Path(out).write_text(json.dumps(report, indent=2))
        print(f"Saved to {out}")
    return report


# ---- saved replays ---------------------------------------------------------------------------

def _store(s):
    from .store import Store
    return Store(s.db_url, recover=False)       # may run beside a live agent


async def replay_run(s, what: str, seed: int, ticks: int) -> int:
    from .engine import Agent
    from .models import Contract, Rule
    strat, expires, res = make(s.strategy, s.strategy_params), None, None
    k = Contract(Rule.SIMULATED, s.sim_payout, "REFUND")
    if what.startswith("sim:"):                  # fixed start time and seed: the same on every computer
        from .adapters.simulated import SPECS, PriceProcess
        sym = what[4:]
        if sym not in SPECS:
            raise SystemExit(f"Unknown simulator feed. Choose from {', '.join('sim:' + x for x in SPECS)}")
        p = PriceProcess(SPECS[sym], seed)
        ts, px = [1.7e9 + i for i in range(ticks)], [p.step() for _ in range(ticks)]
        name, source, tier = what, f"Built-in simulator, seed {seed}", "SIMULATED"
    elif Path(what).exists():
        from .realdata import load_csv
        ts, px = load_csv(what)
        name, source, tier = Path(what).name[:80], "Recorded file", "FILE"
    else:
        for a in Agent.build_adapters(type("S", (), {"s": s})()):
            try:
                inst = next((i for i in await a.instruments() if i.id == what), None)
            except Exception as e:
                print(f"{a.name}: {_err(e)}")
                continue
            if inst:
                k = await a.contract(inst, s.expiry_s)
                ts, px = await a.history(inst)
                name, source, tier = inst.id, inst.source, inst.tier.value
                res = getattr(a, "history_resolution_s", None)
                expires = None if a.prices_storable else time.time() + s.broker_price_retention_h * 3600
                break
        else:
            raise SystemExit(f"{what} is not a file and no configured provider offers it.")
    if len(ts) < 200:
        raise SystemExit(f"Only {len(ts)} prices available. That is too few for a replay.")
    row, blob = await asyncio.to_thread(replay.build, ts, px, replay.config(s, strat, k, res), name, source, tier,
                                        "manual", None, True)
    rid, new = _store(s).save_replay(row, blob, expires, s.keep_replay_data)
    print(f"Replay {rid} {'saved' if new else 'was already saved, with the same prices, settings and code'}")
    _show(_store(s).replay(rid)[0])
    return rid


def _line(st) -> str:
    n = st["wins"] + st["losses"]
    if not n:
        return "no finished trades"
    return (f"{n} trades, {st['win_rate']:.1%} won (95% range {st['ci95'][0]:.1%} to {st['ci95'][1]:.1%}), "
            f"{st['breakeven']:.1%} needed, {st['profit_per_stake']:+.1%} per stake, "
            f"{'above' if st['beats_breakeven'] else 'NOT proven above'} break-even")


def _show(r):
    c = r["config"]
    print(f"  {r['instrument']} ({r['source']}), {r['prices']:,} prices over {(r['last_ts'] - r['first_ts']) / 3600:.1f} hours")
    print(f"  {c['strategy']} {c['params']}, {c['candle_seconds']}s candles, {c['expiry_s']:g}s expiry, payout {c['payout']:.0%}")
    if c.get("price_resolution_s"):
        print(f"  Built from {c['price_resolution_s']:g}-second bars, so entry and exit prices are approximate.")
    print(f"  This strategy: {_line(r['stats'])}")
    if w := r["walk_forward"]:
        print(f"  Settings chosen on past data, scored on later data: {_line(w['out_of_sample'])}")
    print(f"  Confidence: {r['model']['reason']}")
    print(f"  Fingerprint: prices {r['data_sha'][:12]}, trades {r['trades_sha'][:12]}")


def replay_list(s):
    rows = _store(s).replays(50)
    for r in rows:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["created"]))
        chk = "not checked" if r["checked"] is None else "check passed" if r["check_ok"] else "CHECK FAILED"
        print(f"{r['id']:>4}  {when}  {r['origin']:<6} {r['instrument']:<18} {_line(r['stats'])}  [{chk}"
              f"{'' if r['rerunnable'] else ', prices erased'}]")
    if not rows:
        print("No saved replays yet.")


def replay_show(s, rid):
    found = _store(s).replay(rid)
    if not found:
        raise SystemExit(f"No replay {rid}")
    print(f"Replay {rid}")
    _show(found[0])


def replay_verify(s, rid) -> bool:
    try:
        r = replay.verify(_store(s), rid)
    except KeyError:
        raise SystemExit(f"No replay {rid}")
    print({True: "PASS", False: "FAIL", None: "CANNOT CHECK"}[r["ok"]] + ": " + r["note"])
    return r["ok"] is True


# ---- alerts ----------------------------------------------------------------------------------

async def test_alert(s, confirm: bool = False, notifier=None) -> bool:
    """Send through the real services, print their receipts, and check that the message is really there."""
    from .notify import Notifier
    n = notifier or Notifier(s, on_delivery=_store(s).add_delivery)
    if not n.enabled:
        print("No alert channel is set up. Quickest: install the free ntfy app, subscribe to the topic below,\n"
              "and put this line in .env (no account needed; keep the name private):\n\n"
              f"  OTC_NTFY_TOPIC=otc-{secrets.token_hex(8)}\n\nFor Telegram, run: python -m otc_agent telegram-setup")
        await n.stop()
        return False
    good = True
    for r in await n.deliver("OTC Signal Agent: test message\nAlerts are working."):
        print(f"{r.channel}: " + (f"accepted in {r.latency_ms:.0f} ms ({r.receipt})" if r.ok else f"FAILED. {r.error}"))
        good &= r.ok
        if r.ok and r.channel == "ntfy":
            try:
                there = await n.ntfy_stored(r.receipt)
            except Exception as e:
                there = False
                print(f"ntfy: could not read the topic back ({type(e).__name__})")
            print("ntfy: " + ("read back from the server, so subscribers receive it" if there else "NOT found on the server"))
            good &= there
        if r.ok and r.channel == "telegram" and confirm:
            print("telegram: press \"I got it\" in the chat within 60 seconds")
            try:
                took = await n.telegram_confirm()
                print(f"telegram: confirmed by you after {took:.1f} s" if took else "telegram: button was not pressed")
                good &= took is not None
            except Exception as e:              # the address holds the token, so only the type is shown
                code = getattr(getattr(e, "response", None), "status_code", "")
                print(f"telegram: could not wait for the button ({type(e).__name__} {code})")
                good = False
    await n.stop()
    return good


async def telegram_setup(s, wait_s: float = 90, transport=None) -> int | None:
    """Find the chat ID, which is the step people usually get stuck on."""
    from .notify import Notifier
    if not s.telegram_token:
        print("1. In Telegram, open @BotFather, send /newbot and follow the steps.\n"
              "2. Put the token in .env as OTC_TELEGRAM_TOKEN=...\n3. Run this command again.")
        return None
    n = Notifier(s, transport)
    try:
        me = await n.telegram_call("getMe")
        print(f"Open @{me.get('username')} in Telegram and send it any message. Waiting up to {wait_s:.0f} s...")
        end, offset = time.monotonic() + wait_s, None
        while time.monotonic() < end:
            hold = int(min(10, max(1, end - time.monotonic())))
            for u in await n.telegram_call("getUpdates", http_timeout=hold + 8, timeout=hold,
                                           **({"offset": offset} if offset else {})) or []:
                offset = u["update_id"] + 1
                if chat := (u.get("message") or u.get("channel_post") or {}).get("chat"):
                    print(f"\nFound {chat.get('title') or chat.get('first_name') or 'chat'}. Put this line in .env:\n\n"
                          f"  OTC_TELEGRAM_CHAT_ID={chat['id']}\n\nThen run: python -m otc_agent test-alert --confirm")
                    return chat["id"]
        print("No message arrived.")
    except Exception as e:
        code = getattr(getattr(e, "response", None), "status_code", "")
        print(f"Telegram said no ({type(e).__name__} {code})." + (" The token is wrong." if code in (401, 404) else ""))
    finally:
        await n.stop()
    return None
