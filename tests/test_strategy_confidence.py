import random

import numpy as np

from otc_agent.adapters.simulated import SPECS, PriceProcess
from otc_agent.backtest import build_runs, featurise, summarise, trades, walk_forward
from otc_agent.confidence import INSUFFICIENT, ConfidenceModel, ece, wilson
from otc_agent.models import Contract, Rule
from otc_agent.paper import settle
from otc_agent.strategies import DEFAULTS, WARMUP, compute, make, vector

K = Contract(Rule.SIMULATED, 0.8, "REFUND")


def bars(n, seed=1):
    r = np.random.default_rng(seed)
    c = 1 + np.cumsum(r.normal(0, 1e-4, n))
    o = np.concatenate([[1], c[:-1]])
    return o, np.maximum(o, c) + 1e-5, np.minimum(o, c) - 1e-5, c


def sim(sym, n, seed):
    p = PriceProcess(SPECS[sym], seed)
    return [1.7e9 + i for i in range(n)], [p.step() for _ in range(n)]


def test_no_look_ahead_or_repainting():
    """Adding future candles must not change any earlier feature or signal."""
    b = bars(400)
    full = compute(*b)
    for cut in (60, 150, 299):
        part = compute(*(x[:cut] for x in b))
        for k in full:
            np.testing.assert_allclose(part[k], full[k][:cut], atol=1e-12, err_msg=k)
        for name in DEFAULTS:
            s = make(name)
            assert (s.signals(part) == s.signals(full)[:cut]).all()


def test_live_window_matches_full_history():
    b = bars(1200)
    full, live = compute(*b), compute(*(x[-250:] for x in b))
    for d in (1, -1):
        np.testing.assert_allclose(vector(live, 249, d), vector(full, 1199, d), rtol=1e-4, atol=1e-4)


def test_warmup_and_flat_market_abstain():
    assert not make("mean_reversion").signals(compute(*bars(200)))[:WARMUP].any()
    flat = compute(*[np.ones(200)] * 4)
    assert all(np.isfinite(v).all() for v in flat.values())
    assert not any(make(n).signals(flat).any() for n in DEFAULTS)


def test_direction_symmetry():
    o, h, l, c = bars(600)
    a, m = compute(o, h, l, c), compute(2 - o, 2 - l, 2 - h, 2 - c)
    for n in DEFAULTS:
        assert (make(n).signals(a) == -make(n).signals(m)).all()


def test_settlement_rules():
    broker = Contract(Rule.BROKER, 0.887, "LOSS")
    assert settle(1, 1.0, 1.1, K) == ("WIN", 0.8) and settle(-1, 1.0, 1.1, K) == ("LOSS", -1.0)
    assert settle(1, 1.0, 1.0, K) == ("TIE", 0.0)
    assert settle(1, 1.0, 1.0, broker) == ("LOSS", -1.0) and settle(-1, 1.0, 1.0, broker)[0] == "LOSS"
    assert abs(K.breakeven - 0.5556) < 1e-3


def test_backtest_uses_prices_after_the_signal():
    ts, px = sim("CALIB", 40000, 3)
    f = featurise(build_runs(ts, px, 5))
    rows = trades(f, ts, px, make("mean_reversion"), 8, 15, K)
    assert rows
    last = -1
    for r in rows:
        assert r["ts"] >= last                          # never overlapping
        last = r["end"]
        assert r["end"] == r["ts"] + 23
        a, b = px[ts.index(r["ts"] + 8)], px[ts.index(r["ts"] + 23)]
        assert r["result"] == settle(r["d"], a, b, K)[0]


def test_random_walk_has_no_edge():
    ts, px = sim("EURUSD", 300_000, 11)
    f = featurise(build_runs(ts, px, 5))
    for n in DEFAULTS:
        s = summarise(trades(f, ts, px, make(n), 8, 15, K), K)
        assert not s["beats_breakeven"]
        assert abs(s["win_rate"] - 0.5) < 4 * (0.25 / s["trades"]) ** 0.5
    assert not walk_forward(f, ts, px, 8, 15, K)["out_of_sample"]["beats_breakeven"]


def synth(n, edge, seed=0):
    r = np.random.default_rng(seed)
    X = r.normal(size=(n, 10))
    p = 1 / (1 + np.exp(-edge * X[:, 0]))
    return np.arange(n) * 60.0, X, (r.random(n) < p).astype(int), p


def test_confidence_calibrates_a_real_edge():
    ts, X, y, p = synth(6000, 0.8)
    m = ConfidenceModel.train(ts, X, y, 23)
    assert m.ready, m.reason
    got = np.array([m.score(x)["probability"] for x in X[-500:]])
    assert np.abs(got - p[-500:]).mean() < 0.05
    s = m.score(X[-1])
    assert s["factors"][0]["name"] == "stretch"         # the feature that truly drives the outcome


def test_confidence_refuses_noise_and_small_samples():
    shown = sum(ConfidenceModel.train(*synth(3000, 0, s)[:3], 23).ready for s in range(40))
    assert shown <= 4                                   # nominal false-alarm rate is 5%
    m = ConfidenceModel.train(*synth(200, 3)[:3], 23)
    s = m.score([0] * 10)
    assert s["probability"] is None and s["label"] == INSUFFICIENT


def test_confidence_judges_on_later_data_only():
    """An edge that dies before the test period must not produce percentages."""
    ts, X, y, _ = synth(4000, 1.0)
    r = np.random.default_rng(5)
    y[3000:] = r.integers(0, 2, 1000)
    assert not ConfidenceModel.train(ts, X, y, 23).ready


def test_ece_and_wilson():
    p = np.repeat([0.2, 0.8], 500)
    y = np.array(([1] * 100 + [0] * 400) + ([1] * 400 + [0] * 100))
    assert ece(p, y, 2)[0] < 1e-9 and abs(ece(1 - p, y, 2)[0] - 0.6) < 1e-9
    lo, hi = wilson(50, 100)
    assert abs(lo - 0.404) < 0.002 and abs(hi - 0.596) < 0.002 and wilson(0, 0) == (0, 1)


def test_indicators_match_independent_pandas_formulas():
    import pandas as pd
    o, h, l, c = bars(1500, 4)
    f, C = compute(o, h, l, c), pd.Series(c)
    d = C.diff()
    up, dn = (x.ewm(alpha=1 / 7, adjust=False).mean() for x in (d.clip(lower=0).fillna(0), (-d).clip(lower=0).fillna(0)))
    macd = C.ewm(span=12, adjust=False).mean() - C.ewm(span=26, adjust=False).mean()
    ref = {"rsi": 100 - 100 / (1 + up / dn), "z": (C - C.rolling(20).mean()) / C.rolling(20).std(ddof=0),
           "macd_hist": (macd - macd.ewm(span=9, adjust=False).mean()) / f["atr"]}
    for k, v in ref.items():
        np.testing.assert_allclose(f[k][300:], v[300:], rtol=1e-6, atol=1e-6, err_msg=k)
