"""Tick-accurate backtest and walk-forward evaluation using the live code paths."""
from __future__ import annotations

import numpy as np

from .candles import CandleEngine
from .confidence import wilson
from .models import Contract
from .paper import ENTRY_MAX_DELAY_S, settle
from .strategies import GRID, WARMUP, Strategy, compute, make, vector


def build_runs(ts, px, interval: int, max_flat_fill: int = 3) -> list[list]:
    """Contiguous runs of complete candles."""
    eng = CandleEngine(interval, max_flat_fill=max_flat_fill, keep=10 ** 9)
    for t, p in zip(ts, px):
        eng.on_tick(t, p)
    runs, cur = [], []
    for c in eng.closed:
        if cur and (not c.complete or c.segment != cur[-1].segment or c.start != cur[-1].end):
            runs.append(cur)
            cur = []
        if c.complete:
            cur.append(c)
    return [r for r in runs + [cur] if len(r) > WARMUP]


def featurise(runs):
    return [(np.array([c.end for c in r]), compute([c.open for c in r], [c.high for c in r],
                                                   [c.low for c in r], [c.close for c in r])) for r in runs]


def trades(feats, ts, px, strat: Strategy, lead: float, expiry: float, k: Contract,
           max_move_atr: float = 2.5, entry_delay: float = ENTRY_MAX_DELAY_S, exit_age: float = 5.0) -> list[dict]:
    ts, px, out, free_at = np.asarray(ts, float), np.asarray(px, float), [], -np.inf
    for ends, f in feats:
        sig = strat.signals(f)
        for i in np.flatnonzero(sig):
            if ends[i] < free_at:                               # one position at a time, as live
                continue
            at, d = ends[i] + lead, int(sig[i])
            a = np.searchsorted(ts, at, "left")
            b = np.searchsorted(ts, at + expiry, "right") - 1
            if a >= len(ts) or ts[a] > at + entry_delay or b <= a or at + expiry - ts[b] > exit_age \
                    or ts[-1] < at + expiry:
                continue                                        # void: no usable entry or exit price
            before = px[np.searchsorted(ts, at, "right") - 1]
            if abs(before - f["close"][i]) > max_move_atr * f["atr"][i]:
                continue                                        # cancelled before entry, as live
            res, pnl = settle(d, px[a], px[b], k)
            free_at = at + expiry
            out.append({"ts": float(ends[i]), "end": float(free_at), "d": d, "x": vector(f, i, d),
                        "result": res, "pnl": pnl, "er": float(f["er"][i])})
    return out


def summarise(rows: list[dict], k: Contract) -> dict:
    n = sum(r["result"] != "TIE" for r in rows)
    w = sum(r["result"] == "WIN" for r in rows)
    lo, hi = wilson(w, n)
    return {"trades": len(rows), "wins": w, "losses": n - w, "ties": len(rows) - n,
            "win_rate": w / n if n else None, "ci95": [lo, hi], "breakeven": k.breakeven,
            "profit_per_stake": float(np.mean([r["pnl"] for r in rows])) if rows else None,
            "beats_breakeven": bool(n and lo > k.breakeven)}


def walk_forward(feats, ts, px, lead, expiry, k: Contract, folds: int = 5, min_train: int = 30, **kw) -> dict:
    """Pick the best grid entry on all data before each fold, then score it on that fold only."""
    allrows = [(g, trades(feats, ts, px, make(*g), lead, expiry, k, **kw)) for g in GRID]
    start, stop = ts[0], ts[-1]
    edges = np.linspace(start + (stop - start) / (folds + 1), stop, folds + 1)
    oos, picks = [], []
    for a, b in zip(edges[:-1], edges[1:]):
        best = None
        for g, rows in allrows:
            tr = [r for r in rows if r["end"] <= a]
            if len(tr) >= min_train:
                e = np.mean([r["pnl"] for r in tr])
                if best is None or e > best[0]:
                    best = (e, g, rows, len(tr))
        if not best:
            picks.append({"chosen": None})
            continue
        te = [r for r in best[2] if r["ts"] >= a and r["end"] <= b]
        oos += te
        picks.append({"chosen": f"{best[1][0]} {best[1][1]}", "train_trades": best[3],
                      "train_profit_per_stake": float(best[0]),
                      "test": summarise(te, k) if te else None})
    regimes = {n: summarise([r for r in oos if lo <= r["er"] < hi], k)
               for n, lo, hi in (("ranging", 0, .35), ("mixed", .35, .5), ("trending", .5, 1.01))}
    in_sample = max(((float(np.mean([r["pnl"] for r in rows])), f"{g[0]} {g[1]}", len(rows))
                     for g, rows in allrows if len(rows) >= min_train), default=None)
    return {"out_of_sample": summarise(oos, k), "folds": picks, "by_regime": regimes,
            "best_in_sample": in_sample and {"profit_per_stake": in_sample[0], "strategy": in_sample[1],
                                             "trades": in_sample[2]}}
