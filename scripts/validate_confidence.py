"""How often does the confidence engine show percentages when it should not, and when it should?

Generated prices only. Each run is also retrained 40 times as 1,000 more results arrive, as the live agent does,
because repeated testing is where false alarms come from.
    python scripts/validate_confidence.py [noise_runs] [pattern_runs]
"""
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, ".")
from otc_agent.adapters.simulated import SPECS, PriceProcess          # noqa: E402
from otc_agent.confidence import ConfidenceModel, wilson              # noqa: E402
from otc_agent.replay import replay_rows                              # noqa: E402
from otc_agent.strategies import DEFAULTS                             # noqa: E402

CFG = {"strategy": "mean_reversion", "params": DEFAULTS["mean_reversion"], "candle_seconds": 5, "max_flat_fill": 3,
       "entry_lead_s": 8, "expiry_s": 15, "max_move_atr": 2.5, "payout": 0.8, "tie": "REFUND", "rule": "SIMULATED_RULE"}


def rows(sym, seed, n):
    p = PriceProcess(SPECS[sym], seed)
    r = [x for x in replay_rows([1.7e9 + i for i in range(n)], [p.step() for _ in range(n)], CFG) if x["result"] != "TIE"]
    return [x["ts"] for x in r], [x["x"] for x in r], [x["result"] == "WIN" for x in r]


SIZE = {"CALIB": (1_400_000, 3300)}          # prices to generate, results the live agent has when it starts
DEFAULT_SIZE = (800_000, 2200)


def looks(data, start, train=ConfidenceModel.train, step=25, count=40):
    """(on at first look, ever on, share of looks on)"""
    ts, X, y = data
    on, was = [], False
    for k in range(count + 1):
        n = start + k * step
        if n > len(y):
            raise SystemExit(f"only {len(y)} results generated, {n} needed")
        m = train(ts[:n], X[:n], y[:n], 23, was)
        was = m.ready
        on.append(was)
    return on[0], any(on), sum(on) / len(on)


def one(job):
    sym, seed = job
    n, start = SIZE.get(sym, DEFAULT_SIZE)
    return sym, looks(rows(sym, seed, n), start)


if __name__ == "__main__":
    noise, pattern = (int(a) for a in (sys.argv[1:] + ["60", "30"])[:2])
    jobs = [(("EURUSD", "USDBRL")[i % 2], 1000 + i) for i in range(noise)] + [("CALIB", 5000 + i) for i in range(pattern)]
    with ProcessPoolExecutor() as ex:
        got = list(ex.map(one, jobs))
    out = {}
    for name, sel in (("no_pattern", [r for s, r in got if s != "CALIB"]), ("real_pattern", [r for s, r in got if s == "CALIB"])):
        if sel:
            a, b = sum(r[0] for r in sel), sum(r[1] for r in sel)
            out[name] = {"runs": len(sel), "shown_at_first_test": a, "shown_at_any_of_41_tests": b,
                         "any_test_95pct_range": [round(abs(v), 4) for v in wilson(b, len(sel))], "share_of_tests_shown": sum(r[2] for r in sel) / len(sel)}
    print(json.dumps(out, indent=1))
    Path("results").mkdir(exist_ok=True)
    Path("results/confidence_validation.json").write_text(json.dumps(out, indent=1))
