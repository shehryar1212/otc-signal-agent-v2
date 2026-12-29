"""Indicators, features and deterministic strategies.

Everything here is causal: element i uses candles 0..i only. Live trading and
backtesting call the same functions, so they cannot drift apart.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

WARMUP = 40          # candles needed before any signal
WINDOW = 250         # candles used live


def ema(x, n):
    a, out = 2 / (n + 1), np.empty(len(x))
    s = x[0]
    for i, v in enumerate(x):
        s += a * (v - s)
        out[i] = s
    return out


def wilder(x, n):
    out, s = np.empty(len(x)), x[0]
    for i, v in enumerate(x):
        s += (v - s) / n
        out[i] = s
    return out


def rsi(c, n):
    d = np.diff(c, prepend=c[0])
    up, dn = wilder(np.maximum(d, 0), n), wilder(np.maximum(-d, 0), n)
    tot = up + dn
    return np.where(tot > 0, 100 * up / np.where(tot > 0, tot, 1), 50.0)


def _roll(x, n, fn):
    """fn over trailing windows, shorter at the start."""
    pad = np.concatenate([np.full(n - 1, np.nan), x])
    return fn(np.lib.stride_tricks.sliding_window_view(pad, n), axis=1)


def _div(a, b):
    b = np.asarray(b, float)
    return np.where(b > 0, a / np.where(b > 0, b, 1), 0.0)


def compute(o, h, l, c) -> dict[str, np.ndarray]:
    o, h, l, c = (np.asarray(v, float) for v in (o, h, l, c))
    prev = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h, prev) - np.minimum(l, prev)
    atr = wilder(tr, 14)
    mean, sd = _roll(c, 20, np.nanmean), _roll(c, 20, np.nanstd)
    macd = ema(c, 12) - ema(c, 26)
    step = np.abs(c - prev)
    lag = np.concatenate([np.full(10, c[0]), c[:-10]]) if len(c) > 10 else np.full(len(c), c[0])
    er = np.clip(_div(np.abs(c - lag), _roll(step, 10, np.nansum)), 0, 1)
    sign, streak = np.sign(c - o), np.zeros(len(c))
    for i in range(len(c)):
        streak[i] = sign[i] + (streak[i - 1] if i and sign[i] == np.sign(streak[i - 1]) and sign[i] else 0)
    rng = h - l
    return {
        "close": c, "atr": atr,
        "z": _div(c - mean, sd),
        "rsi": rsi(c, 7),
        "ema_gap": _div(ema(c, 5) - ema(c, 20), atr),
        "macd_hist": _div(macd - ema(macd, 9), atr),
        "body": _div(c - o, rng),
        "upper_wick": _div(h - np.maximum(o, c), rng),
        "lower_wick": _div(np.minimum(o, c) - l, rng),
        "er": er,
        "streak": streak,
        "vol": _div(atr, _roll(atr, 40, np.nanmean)),
        "to_high": _div(_roll(h, 20, np.nanmax) - c, atr),
        "to_low": _div(c - _roll(l, 20, np.nanmin), atr),
    }


FEATURES = ["stretch", "rsi", "trend", "macd", "body", "rejection", "streak", "efficiency",
            "volatility", "room"]
FEATURE_TEXT = {
    "stretch": "distance from the 20-candle mean", "rsi": "RSI(7)", "trend": "EMA 5/20 trend",
    "macd": "MACD momentum", "body": "last candle body", "rejection": "wick rejection",
    "streak": "run of same-colour candles", "efficiency": "trendiness of the market",
    "volatility": "volatility versus normal", "room": "room to recent support/resistance",
}


def vector(f: dict, i: int, d: int) -> list[float]:
    """Model features at candle i, signed so that positive always favours direction d."""
    room = f["to_high"][i] if d > 0 else f["to_low"][i]
    wick = (f["lower_wick"][i] - f["upper_wick"][i]) * d
    v = [f["z"][i] * d, (f["rsi"][i] - 50) / 50 * d, f["ema_gap"][i] * d, f["macd_hist"][i] * d,
         f["body"][i] * d, wick, np.clip(f["streak"][i], -8, 8) * d, f["er"][i], f["vol"][i],
         min(room, 10)]
    return [float(x) for x in v]


@dataclass
class Strategy:
    name: str
    params: dict

    def signals(self, f) -> np.ndarray:
        d = RULES[self.name](f, self.params).astype(int)
        d[:WARMUP] = 0
        d[f["atr"] <= 0] = 0
        return d

    def explain(self, f, i, d) -> list[str]:
        side = "below" if f["z"][i] < 0 else "above"
        regime = "ranging" if f["er"][i] < 0.35 else "trending" if f["er"][i] > 0.5 else "mixed"
        out = [f"Price is {abs(f['z'][i]):.1f} standard deviations {side} its 20-candle mean",
               f"RSI(7) is {f['rsi'][i]:.0f}",
               f"Market is {regime} (efficiency {f['er'][i]:.2f})"]
        if self.name == "momentum":
            out.append(f"EMA 5/20 gap is {f['ema_gap'][i]:+.2f} ATR with body ratio {abs(f['body'][i]):.0%}")
        if self.name == "streak_fade":
            out.append(f"{abs(int(f['streak'][i]))} candles in a row in one direction")
        return out


def _mean_reversion(f, p):
    calm = f["er"] <= p["er_max"]
    up = calm & (f["z"] <= -p["z"]) & (f["rsi"] <= p["rsi"])
    dn = calm & (f["z"] >= p["z"]) & (f["rsi"] >= 100 - p["rsi"])
    return up.astype(int) - dn.astype(int)


def _momentum(f, p):
    on = f["er"] >= p["er_min"]
    up = on & (f["ema_gap"] > 0.3) & (f["macd_hist"] > 0) & (f["body"] >= p["body"])
    dn = on & (f["ema_gap"] < -0.3) & (f["macd_hist"] < 0) & (f["body"] <= -p["body"])
    return up.astype(int) - dn.astype(int)


def _streak_fade(f, p):
    up = (f["streak"] <= -p["n"]) & (f["z"] <= -p["z"])
    dn = (f["streak"] >= p["n"]) & (f["z"] >= p["z"])
    return up.astype(int) - dn.astype(int)


RULES = {"mean_reversion": _mean_reversion, "momentum": _momentum, "streak_fade": _streak_fade}
DEFAULTS = {
    "mean_reversion": {"z": 1.8, "rsi": 25, "er_max": 0.6},
    "momentum": {"er_min": 0.5, "body": 0.6},
    "streak_fade": {"n": 4, "z": 1.0},
}
GRID = [("mean_reversion", {"z": z, "rsi": r, "er_max": 0.6}) for z in (1.5, 1.8, 2.1) for r in (20, 30)] + \
       [("momentum", {"er_min": e, "body": b}) for e in (0.4, 0.6) for b in (0.5, 0.7)] + \
       [("streak_fade", {"n": n, "z": z}) for n in (3, 4, 5) for z in (0.5, 1.2)]


def make(name: str, params: dict | None = None) -> Strategy:
    if name not in RULES:
        raise ValueError(f"unknown strategy {name!r}; choose from {sorted(RULES)}")
    return Strategy(name, {**DEFAULTS[name], **(params or {})})
