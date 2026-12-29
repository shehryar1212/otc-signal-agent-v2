"""Measured confidence: logistic regression, Platt scaling, chronological evaluation.

A probability is shown only when the model, on later data it never saw, is
(1) calibrated, (2) significantly better than a coin flip, (3) not significantly worse
than simply quoting the historical win rate and (4) useful in most of five consecutive
later periods, not only in the newest one.
Otherwise the answer is "Insufficient evidence for calibrated confidence".

The model is retrained and retested often, and repeated testing finds luck. So switching
percentages on needs stronger evidence (T_ON) than keeping them on (T_KEEP). Percentages
that stop matching live results are switched off (see drift()).
"""
from __future__ import annotations

import math
import warnings
from dataclasses import dataclass, field

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from .strategies import FEATURES, FEATURE_TEXT

# scikit-learn 1.10+ renames C; both spellings work below 1.14 (pinned in requirements.txt)
warnings.filterwarnings("ignore", message="'C' was deprecated")

INSUFFICIENT = "Insufficient evidence for calibrated confidence"
MIN_TOTAL, MIN_TEST, MAX_ECE = 1500, 300, 0.06
T_ON, T_KEEP, Z_CAL = 2.33, 1.645, 2.58
FOLDS, MIN_GOOD_FOLDS, BLOCK = 5, 4, 10
DRIFT_MIN = 50


def wilson(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p, d = wins / n, 1 + z * z / n
    m = (p + z * z / (2 * n)) / d
    w = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return m - w, m + w


def ece(p, y, bins: int = 5) -> tuple[float, list[dict]]:
    """Expected calibration error over equal-count bins."""
    order, total, table = np.argsort(p, kind="stable"), 0.0, []
    for idx in np.array_split(order, bins):
        if len(idx):
            a, b = float(p[idx].mean()), float(y[idx].mean())
            total += abs(a - b) * len(idx) / len(p)
            table.append({"predicted": a, "actual": b, "n": int(len(idx))})
    return total, table


def block_t(gain) -> float:
    """t statistic of the mean using blocks of consecutive trades, so clustered luck is not over-counted."""
    m = np.array([b.mean() for b in np.array_split(np.asarray(gain, float), max(2, len(gain) // BLOCK))])
    se = m.std(ddof=1) / math.sqrt(len(m))
    return float(m.mean() / se) if se > 0 else 0.0


def calibration_z(p, y) -> float:
    """Spiegelhalter's test. Beyond about +-2.6 the percentages do not match what happened."""
    p, y = np.clip(p, 1e-6, 1 - 1e-6), np.asarray(y, float)
    v = ((1 - 2 * p) ** 2 * p * (1 - p)).sum()
    return float(((y - p) * (1 - 2 * p)).sum() / math.sqrt(v)) if v > 1e-12 else 0.0


def bias_z(p, y) -> float:
    """Negative: fewer wins than promised."""
    p, y = np.asarray(p, float), np.asarray(y, float)
    return float((y - p).sum() / math.sqrt(max(1e-9, (p * (1 - p)).sum())))


def auc(p, y) -> float | None:
    """Chance that a winning signal was given a higher percentage than a losing one."""
    y = np.asarray(y) == 1
    a, b = int(y.sum()), int((~y).sum())
    if not a or not b:
        return None
    _, inv, cnt = np.unique(p, return_inverse=True, return_counts=True)
    rank = (np.cumsum(cnt) - (cnt - 1) / 2)[inv]
    return float((rank[y].sum() - a * (a + 1) / 2) / (a * b))


def expected_ece(p, draws: int = 200) -> float:
    """The calibration error a perfectly calibrated model would show by chance on this sample."""
    r = np.random.default_rng(0)
    return float(np.mean([ece(p, (r.random(len(p)) < p).astype(int))[0] for _ in range(draws)]))


def drift(p, y) -> str | None:
    """Do percentages already shown to the user still match results? Returns the problem, or None."""
    if len(p) < DRIFT_MIN:
        return None
    p, y = np.asarray(p, float), np.asarray(y, float)
    if bias_z(p, y) < -T_ON:
        return f"Live results no longer match: {p.mean():.0%} was shown on average but {y.mean():.0%} won ({len(p)} signals)"
    if block_t(0.25 - (p - y) ** 2) < -T_ON:
        return f"Live percentages have been worse than a coin flip over {len(p)} signals"
    return None


def metrics(p, y, base: float) -> dict:
    q = np.clip(p, 1e-6, 1 - 1e-6)
    err, table = ece(p, y)
    b_model, b_base = (p - y) ** 2, (base - y) ** 2

    def t_stat(other):                          # paired test: is the model's squared error lower?
        g = other - b_model
        se = g.std(ddof=1) / math.sqrt(len(y))
        return float(g.mean() / se) if se > 0 else 0.0
    pick = p >= 0.5
    tp = int((pick & (y == 1)).sum())
    return {
        "n_test": int(len(y)), "brier": float(b_model.mean()), "brier_base_rate": float(b_base.mean()),
        "log_loss": float(-(y * np.log(q) + (1 - y) * np.log(1 - q)).mean()),
        "ece": float(err), "accuracy": float((pick == (y == 1)).mean()),
        "precision": tp / max(1, int(pick.sum())), "recall": tp / max(1, int((y == 1).sum())),
        "win_rate_test": float(y.mean()), "t_vs_coin": t_stat((0.5 - y) ** 2), "t_vs_base": t_stat(b_base),
        "reliability": table, "t_block": block_t(0.25 - b_model), "calibration_z": calibration_z(p, y),
        "bias_z": bias_z(p, y), "auc": auc(p, y), "ece_by_chance": expected_ece(q),
    }


def _fit(X, y, fit, cal):
    """Scaler, weights and intercept: fitted on `fit`, calibrated on the later `cal`. None if too thin."""
    if min(fit.sum(), cal.sum()) < 50 or min(len(set(y[fit])), len(set(y[cal]))) < 2:
        return None
    sc = StandardScaler().fit(X[fit])
    lr = LogisticRegression(C=0.05, max_iter=500).fit(sc.transform(X[fit]), y[fit])
    platt = LogisticRegression(C=1.0).fit(lr.decision_function(sc.transform(X[cal]))[:, None], y[cal])
    a, b = float(platt.coef_[0, 0]), float(platt.intercept_[0])
    return sc, lr.coef_[0] * a, float(lr.intercept_[0]) * a + b


def _predict(model, X):
    sc, w, b = model
    return 1 / (1 + np.exp(-(sc.transform(np.asarray(X, float)) @ w + b)))


def forward_test(ts, X, y, horizon_s: float) -> dict:
    """Refit before each of five consecutive periods and score only that period. Inputs sorted by time."""
    n, folds, gains, ps, ys = len(y), [], [], [], []
    cuts = [int(n * f) for f in np.linspace(0.4, 1.0, FOLDS + 1)]
    for a, b in zip(cuts[:-1], cuts[1:]):
        split = ts[int(a * .75)]
        model = _fit(X, y, ts < split - horizon_s, (ts >= split) & (ts < ts[a] - horizon_s))
        if model is None:
            continue
        p, t = _predict(model, X[a:b]), y[a:b]
        g = 0.25 - (p - t) ** 2
        folds.append({"n": b - a, "from": float(ts[a]), "predicted": float(p.mean()), "actual": float(t.mean()),
                      "gain": float(g.mean())})
        gains.append(g), ps.append(p), ys.append(t)
    if not folds:
        return {"folds": [], "good": 0, "t_block": 0.0}
    p, t = np.concatenate(ps), np.concatenate(ys)
    return {"folds": folds, "good": sum(f["gain"] > 0 for f in folds), "n": len(t),
            "t_block": block_t(np.concatenate(gains)), "calibration_z": calibration_z(p, t), "auc": auc(p, t)}


@dataclass
class ConfidenceModel:
    ready: bool = False
    reason: str = "Not trained yet"
    report: dict = field(default_factory=dict)
    base_rate: float | None = None
    n: int = 0
    _sc: object = None
    _w: np.ndarray | None = None      # final log-odds weights per standardised feature
    _b: float = 0.0

    @classmethod
    def train(cls, ts, X, y, horizon_s: float = 0.0, was_ready: bool = False) -> "ConfidenceModel":
        """Oldest 60% fits the model, next 20% calibrates it, newest 20% judges it.

        horizon_s: outcomes within this time before a split are purged so labels cannot leak.
        was_ready: percentages are already on, so the lower T_KEEP evidence level applies.
        """
        ts, X, y = np.asarray(ts, float), np.asarray(X, float), np.asarray(y, int)
        n = len(y)
        m = cls(n=n, base_rate=float(y.mean()) if n else None)
        if n < MIN_TOTAL:
            m.reason = f"{n} resolved outcomes so far; at least {MIN_TOTAL} are needed"
            return m
        order = np.argsort(ts, kind="stable")
        ts, X, y = ts[order], X[order], y[order]
        t1, t2 = ts[int(n * .6)], ts[int(n * .8)]
        tr, ca, te = ts < t1 - horizon_s, (ts >= t1) & (ts < t2 - horizon_s), ts >= t2
        if min(tr.sum(), ca.sum(), te.sum()) < 50 or te.sum() < MIN_TEST or \
                min(len(set(y[tr])), len(set(y[ca]))) < 2:
            m.reason = "Too few outcomes in one of the train / calibrate / test periods"
            return m
        m._sc, m._w, m._b = _fit(X, y, tr, ca)
        base = float(y[tr | ca].mean())
        m.report = metrics(m._p(X[te]), y[te], base) | {"n_train": int(tr.sum()), "n_calibrate": int(ca.sum())}
        r = m.report
        fw = r["forward"] = forward_test(ts, X, y, horizon_s)
        need = r["evidence_needed"] = T_KEEP if was_ready else T_ON
        r["sorts_signals"] = r["t_vs_base"] > 1.645
        if r["ece"] > MAX_ECE:
            m.reason = f"Calibration error {r['ece']:.1%} on unseen data is above the {MAX_ECE:.0%} limit"
        elif abs(r["calibration_z"]) > Z_CAL or abs(r["bias_z"]) > Z_CAL:
            m.reason = "On unseen data the percentages did not match the results"
        elif min(r["t_vs_coin"], r["t_block"]) < 1.645:
            m.reason = "On unseen data the model does no better than a coin flip"
        elif min(r["t_vs_coin"], r["t_block"]) < need:
            m.reason = "On unseen data the model looks better than a coin flip, but not by enough to rule out luck"
        elif r["t_vs_base"] < -1.645:
            m.reason = "On unseen data the model is worse than the plain historical win rate"
        elif fw["good"] < MIN_GOOD_FOLDS or fw["t_block"] < need:
            m.reason = f"The model helped in only {fw['good']} of {FOLDS} later periods" \
                if fw["good"] < MIN_GOOD_FOLDS else "Over five later periods the gain is too small to rule out luck"
        else:
            m.ready, m.reason = True, f"Calibrated on {r['n_test']} unseen outcomes (error {r['ece']:.1%})"
            if not r["sorts_signals"]:
                m.reason += ". It mostly reflects the average win rate, not a difference between signals"
        return m

    def _p(self, X):
        return 1 / (1 + np.exp(-(self._sc.transform(np.asarray(X, float)) @ self._w + self._b)))

    def score(self, x: list[float]) -> dict:
        if not self.ready:
            return {"probability": None, "label": INSUFFICIENT, "reason": self.reason, "factors": []}
        z = self._sc.transform([x])[0]
        c = z * self._w
        top = sorted(range(len(c)), key=lambda i: -abs(c[i]))[:4]
        return {"probability": float(self._p([x])[0]), "label": "Calibrated probability", "reason": self.reason,
                "factors": [{"name": FEATURES[i], "text": FEATURE_TEXT[FEATURES[i]],
                             "log_odds": float(c[i]), "raises": bool(c[i] > 0)} for i in top]}

    def summary(self) -> dict:
        return {"ready": self.ready, "reason": self.reason, "n": self.n,
                "base_rate": self.base_rate, "report": self.report}
