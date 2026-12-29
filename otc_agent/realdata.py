"""Backtesting on recorded market data from CSV."""
from __future__ import annotations

import pandas as pd

from .backtest import build_runs, featurise, summarise, trades, walk_forward
from .confidence import ConfidenceModel
from .models import Contract
from .strategies import DEFAULTS, make


def load_csv(path: str):
    """Needs a timestamp column plus price, or bid and ask, or open/high/low/close bars."""
    d = pd.read_csv(path)
    d.columns = [c.lower() for c in d.columns]
    t = d["timestamp"]
    sec = t.astype(float) if pd.api.types.is_numeric_dtype(t) else \
        (pd.to_datetime(t, utc=True, format="ISO8601") - pd.Timestamp(0, tz="UTC")).dt.total_seconds()
    px = d["price"] if "price" in d else (d["bid"] + d["ask"]) / 2 if "bid" in d else d["close"]
    order = sec.argsort(kind="stable")          # recorded files can contain a few out-of-order rows
    return sec.iloc[order].tolist(), px.iloc[order].tolist()


def evaluate(ts, px, interval, lead, expiry, k: Contract, **kw) -> dict:
    feats = featurise(build_runs(ts, px, interval))
    out = {"span_hours": (ts[-1] - ts[0]) / 3600, "prices": len(ts),
           "candles": sum(len(e) for e, _ in feats), "candle_s": interval, "lead_s": lead, "expiry_s": expiry}
    out["default_strategies"] = {n: summarise(trades(feats, ts, px, make(n), lead, expiry, k, **kw), k) for n in DEFAULTS}
    out["walk_forward"] = walk_forward(feats, ts, px, lead, expiry, k, **kw)
    rows = [r for r in trades(feats, ts, px, make("mean_reversion"), lead, expiry, k, **kw) if r["result"] != "TIE"]
    out["confidence_model"] = ConfidenceModel.train([r["ts"] for r in rows], [r["x"] for r in rows],
                                                    [r["result"] == "WIN" for r in rows], lead + expiry).summary()
    return out
