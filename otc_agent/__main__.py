from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from . import cli
from .config import Settings


def main():
    ap = argparse.ArgumentParser(prog="python -m otc_agent")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("run", help="start the agent and dashboard (default)")
    c = sub.add_parser("check", help="test the connection to Deriv and list verified instruments")
    c.add_argument("--route", default="direct")
    c.add_argument("--country", default="unspecified")
    t = sub.add_parser("test-alert", help="send a real test message on every alert channel and show the receipts")
    t.add_argument("--confirm", action="store_true", help="also wait for you to press a button in Telegram")
    sub.add_parser("telegram-setup", help="find your Telegram chat ID")
    p = sub.add_parser("providers", help="test every price provider that has a key: access, prices, speed, delay")
    p.add_argument("--seconds", type=float, default=30)
    r = sub.add_parser("replay", help="saved historical replays").add_subparsers(dest="what", required=True)
    x = r.add_parser("run", help="replay and save")
    x.add_argument("instrument", help="for example sim:CALIB, otc:EURUSD, deriv:R_100, or a CSV file")
    x.add_argument("--seed", type=int, default=2026)
    x.add_argument("--ticks", type=int, default=500_000)
    r.add_parser("list")
    for name in ("show", "verify"):
        r.add_parser(name).add_argument("id", type=int)
    b = sub.add_parser("backtest", help="walk-forward backtest on a CSV of ticks")
    b.add_argument("csv")
    a = ap.parse_args()
    s = Settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)        # request URLs contain the Telegram token

    if a.cmd in (None, "run"):
        import uvicorn

        from .api import create_app
        print(f"\n  Dashboard: http://{s.host}:{s.port}\n")
        uvicorn.run(create_app(s), host=s.host, port=s.port, log_level="warning")
    elif a.cmd == "check":
        asyncio.run(_check(s, a.route, a.country))
    elif a.cmd == "test-alert":
        sys.exit(0 if asyncio.run(cli.test_alert(s, a.confirm)) else 1)
    elif a.cmd == "telegram-setup":
        asyncio.run(cli.telegram_setup(s))
    elif a.cmd == "providers":
        asyncio.run(cli.providers(s, a.seconds))
    elif a.cmd == "replay":
        if a.what == "run":
            asyncio.run(cli.replay_run(s, a.instrument, a.seed, a.ticks))
        elif a.what == "list":
            cli.replay_list(s)
        elif a.what == "show":
            cli.replay_show(s, a.id)
        elif not cli.replay_verify(s, a.id):
            sys.exit(1)
    else:
        from .models import Contract, Rule
        from .realdata import evaluate, load_csv
        ts, px = load_csv(a.csv)
        k = Contract(Rule.SIMULATED, s.sim_payout, "REFUND")
        print(json.dumps(evaluate(ts, px, s.candle_seconds, s.entry_lead_s, s.expiry_s, k), indent=2))


async def _check(s, route, country):
    from .adapters.deriv import DerivAdapter
    from .netcheck import check
    rows = await check(route, country)
    out = Path("results/connectivity.json")
    out.parent.mkdir(exist_ok=True)
    old = json.loads(out.read_text()) if out.exists() else []
    out.write_text(json.dumps(old + rows, indent=2))
    print(f"\nSaved to {out}")
    try:
        a = DerivAdapter(s)
        items = await a.instruments()
        names = [f"{r['underlying_symbol_name']} {k}" for k, r in a.discovered.items()]
        print(f"Deriv lists {len(names)} symbols. Usable here: {[i.name for i in items]}")
        print("EUR/USD OTC listed:", any("EURUSD" in n and "OTC" in n.upper() for n in names),
              "| USD/BRL listed:", any("USDBRL" in n for n in names))
        for i in items:
            print(f"  {i.name}: open={i.is_open}, shortest Rise contract={i.min_duration_s}s")
    except Exception as e:
        print(f"Could not list instruments: {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
