"""Saved historical replays that can be run again later and must give the same answer.

A saved run holds the exact prices, every setting, a fingerprint of the code and every trade.
verify() recomputes the run from the stored prices and compares it trade by trade.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
from pathlib import Path

import numpy as np

from .backtest import build_runs, featurise, summarise, trades, walk_forward
from .confidence import ConfidenceModel
from .models import Contract, Rule
from .strategies import make

CODE = ("backtest.py", "candles.py", "confidence.py", "paper.py", "replay.py", "strategies.py")


def code_sha() -> str:
    """Fingerprint of everything that decides a result. Line endings are ignored (Windows)."""
    h = hashlib.sha256()
    for f in CODE:
        h.update((Path(__file__).parent / f).read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def config(settings, strategy, contract: Contract, resolution_s: float | None = None) -> dict:
    s = settings
    return {"strategy": strategy.name, "params": strategy.params, "candle_seconds": s.candle_seconds,
            "max_flat_fill": s.max_flat_fill, "entry_lead_s": s.entry_lead_s, "expiry_s": s.expiry_s,
            "max_move_atr": s.max_move_atr, "payout": contract.payout, "tie": contract.tie,
            "rule": contract.rule.value, "price_resolution_s": resolution_s}


def contract_of(cfg: dict) -> Contract:
    return Contract(Rule(cfg["rule"]), cfg["payout"], cfg["tie"])


def replay_rows(ts, px, cfg: dict, feats=None) -> list[dict]:
    feats = feats or featurise(build_runs(ts, px, cfg["candle_seconds"], cfg["max_flat_fill"]))
    return trades(feats, ts, px, make(cfg["strategy"], cfg["params"]), cfg["entry_lead_s"], cfg["expiry_s"],
                  contract_of(cfg), cfg["max_move_atr"])


def pack(ts, px) -> tuple[bytes, str]:
    a, b = np.asarray(ts, "<f8"), np.asarray(px, "<f8")
    buf = io.BytesIO()
    np.savez_compressed(buf, ts=a, px=b)
    return buf.getvalue(), hashlib.sha256(a.tobytes() + b.tobytes()).hexdigest()


def unpack(blob: bytes) -> tuple[list[float], list[float]]:
    with np.load(io.BytesIO(blob), allow_pickle=False) as z:
        return z["ts"].tolist(), z["px"].tolist()


def _trades(rows) -> list[list]:
    return [[r["ts"], r["d"], r["result"], round(r["pnl"], 10)] for r in rows]


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def compute(ts, px, cfg: dict, rows=None, full: bool = False) -> dict:
    """Everything that follows from the prices and settings. No clock, no randomness."""
    k, feats = contract_of(cfg), None
    if rows is None or full:
        feats = featurise(build_runs(ts, px, cfg["candle_seconds"], cfg["max_flat_fill"]))
    rows = replay_rows(ts, px, cfg, feats) if rows is None else rows
    done = [r for r in rows if r["result"] != "TIE"]
    model = ConfidenceModel.train([r["ts"] for r in done], [r["x"] for r in done],
                                  [r["result"] == "WIN" for r in done], cfg["entry_lead_s"] + cfg["expiry_s"])
    wf = walk_forward(feats, ts, px, cfg["entry_lead_s"], cfg["expiry_s"], k,
                      max_move_atr=cfg["max_move_atr"]) if full else None
    t = _trades(rows)
    return {"trades": t, "trades_sha": _sha(t), "stats": summarise(rows, k), "model": model.summary(), "walk_forward": wf}


def build(ts, px, cfg, instrument: str, source: str, tier: str, origin: str, rows=None, full=False) -> tuple[dict, bytes]:
    """(database row, compressed prices). Slow part: call it off the event loop."""
    if not ts:
        raise ValueError("no prices to replay")
    blob, data = pack(ts, px)
    code = code_sha()
    out = compute(ts, px, cfg, rows, full)
    return out | {"key": _sha([data, cfg, code, instrument, source, full]), "origin": origin, "instrument": instrument,
                  "source": source, "tier": tier, "config": cfg, "prices": len(ts), "first_ts": float(ts[0]),
                  "last_ts": float(ts[-1]), "data_sha": data, "code_sha": code}, blob


def _differs(a, b, path="") -> str | None:
    """First place two reports differ. Tiny floating-point differences between computers are allowed."""
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return path or "fields"
        return next((d for k in a if (d := _differs(a[k], b[k], f"{path}.{k}".strip(".")))), None)
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return path
        return next((d for i, (x, y) in enumerate(zip(a, b)) if (d := _differs(x, y, f"{path}[{i}]"))), None)
    if isinstance(a, float) or isinstance(b, float):
        same = a is not None and b is not None and math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)
        return None if same else path
    return None if a == b else path


def verify(store, run_id: int) -> dict:
    """Run a saved replay again and compare. Raises KeyError if the run does not exist."""
    found = store.replay(run_id)
    if not found:
        raise KeyError(run_id)
    r, blob = found
    if blob is None:
        return {"id": run_id, "ok": None, "note": "The prices are no longer stored, so this run cannot be repeated. "
                                                  "Its saved results remain."}
    ts, px = unpack(blob)
    changed = "" if code_sha() == r["code_sha"] else " The program has changed since this run was saved."
    if pack(ts, px)[1] != r["data_sha"]:
        ok, note = False, "The stored prices are damaged"
    elif _sha(r["trades"]) != r["trades_sha"]:
        ok, note = False, "The stored trade list is damaged"
    else:
        new = compute(ts, px, r["config"], full=r["walk_forward"] is not None)
        where = "trades" if new["trades_sha"] != r["trades_sha"] else \
            next((f"{k}.{d}" for k in ("stats", "model", "walk_forward") if (d := _differs(json.loads(json.dumps(new[k])), r[k]))), None)
        ok = where is None
        note = (f"Identical: {len(new['trades'])} trades recomputed" if ok else f"Different result ({where})") + "." + changed
    store.mark_replay(run_id, ok, note)
    return {"id": run_id, "ok": ok, "note": note}
