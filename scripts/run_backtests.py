"""Reproduce results/backtest.json. Run scripts/fetch_real_fx.py first."""
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, ".")
from otc_agent.adapters.simulated import SPECS, PriceProcess          # noqa: E402
from otc_agent.models import Contract, Rule                           # noqa: E402
from otc_agent.realdata import evaluate, load_csv                     # noqa: E402

K = Contract(Rule.SIMULATED, 0.80, "REFUND")


def bars(pair):
    """One-minute mid prices at each bar's open. Entry is the next bar's open."""
    b, a = (pd.read_csv(f"data/{pair}-{s}-{y}.csv") for s, y in
            ((f"m1-{x}", "2012" if pair == "gbpusd" else "2013") for x in ("bid", "ask")))
    m = b.merge(a, on="timestamp", suffixes=("_b", "_a"))
    t = (pd.to_datetime(m["timestamp"], utc=True) - pd.Timestamp(0, tz="UTC")).dt.total_seconds()
    ts, px = [], []
    for s, *v in zip(t, *(((m[c + "_b"] + m[c + "_a"]) / 2) for c in ("open", "high", "low", "close"))):
        ts += [s, s + 20, s + 40, s + 59]
        px += v
    return ts, px


res = {"assumed_payout": 0.80, "breakeven_win_rate": K.breakeven, "real_forex_not_otc": {}, "simulated": {}}
ts, px = load_csv("data/audusd-ticks.csv")
for iv, ex in ((5, 15), (15, 30), (30, 60)):
    res["real_forex_not_otc"][f"AUD/USD ticks 2020, {iv}s candles, {ex}s expiry"] = evaluate(ts, px, iv, 8, ex, K)
for pair, name in (("gbpusd", "GBP/USD 1-minute Feb 2012"), ("usdjpy", "USD/JPY 1-minute Feb 2013")):
    t, p = bars(pair)
    for ex in (60, 300):
        res["real_forex_not_otc"][f"{name}, 60s candles, {ex}s expiry"] = \
            evaluate(t, p, 60, 0, ex, K, entry_delay=5, exit_age=65)
for sym in SPECS:
    pr = PriceProcess(SPECS[sym], 2026)
    n = 1_000_000 if sym == "CALIB" else 500_000
    res["simulated"][sym] = evaluate([1.7e9 + i for i in range(n)], [pr.step() for _ in range(n)], 5, 8, 15, K)

Path("results").mkdir(exist_ok=True)
Path("results/backtest.json").write_text(json.dumps(res, indent=1))
for grp in ("real_forex_not_otc", "simulated"):
    print("\n" + grp)
    for k, v in res[grp].items():
        o, b, c = v["walk_forward"]["out_of_sample"], v["walk_forward"]["best_in_sample"], v["confidence_model"]
        f = lambda s: f"n={s['trades']} win={s['win_rate'] or 0:.1%} CI=({s['ci95'][0]:.1%},{s['ci95'][1]:.1%}) profit/stake={s['profit_per_stake'] or 0:+.3f} beats={s['beats_breakeven']}"
        print(f"{k}\n   candles={v['candles']} span={v['span_hours']:.0f}h\n   out-of-sample: {f(o)}\n   best in-sample: {b}")
        for n, s in v["default_strategies"].items():
            print(f"   {n}: {f(s)}")
        print("   confidence:", c["ready"], c["reason"])
