"""Signal history, sessions, statistics and leaderboard (SQLAlchemy; SQLite by default)."""
from __future__ import annotations

import time
from collections import defaultdict

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, LargeBinary, String, create_engine, delete, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from .confidence import ece, wilson

OPEN = ("PENDING", "ALERTED", "ENTERED")
RESOLVED = ("WIN", "LOSS", "TIE")
# also possible: CANCELLED, SUPPRESSED, VOID


class Base(DeclarativeBase):
    pass


class SessionRow(Base):
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    profile: Mapped[str] = mapped_column(String(60))
    started: Mapped[float] = mapped_column(Float)
    ended: Mapped[float | None] = mapped_column(Float)


class SignalRow(Base):
    __tablename__ = "signals"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id"), index=True)
    instrument: Mapped[str] = mapped_column(String(40), index=True)
    instrument_name: Mapped[str] = mapped_column(String(60))
    tier: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(60))
    strategy: Mapped[str] = mapped_column(String(40))
    interval: Mapped[int] = mapped_column(Integer)
    direction: Mapped[int] = mapped_column(Integer)
    signal_ts: Mapped[float] = mapped_column(Float)
    entry_at: Mapped[float] = mapped_column(Float)
    expiry_at: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(12), index=True)
    status_reason: Mapped[str] = mapped_column(String(300), default="")
    probability: Mapped[float | None] = mapped_column(Float)
    confidence_note: Mapped[str] = mapped_column(String(300), default="")
    reasons: Mapped[list] = mapped_column(JSON)
    features: Mapped[list] = mapped_column(JSON)
    rule: Mapped[str] = mapped_column(String(24))
    payout: Mapped[float] = mapped_column(Float)
    stake: Mapped[float] = mapped_column(Float)
    signal_price: Mapped[float | None] = mapped_column(Float)
    entry_price: Mapped[float | None] = mapped_column(Float)
    exit_price: Mapped[float | None] = mapped_column(Float)
    pnl: Mapped[float | None] = mapped_column(Float)
    price_expires: Mapped[float | None] = mapped_column(Float)
    compute_ms: Mapped[float | None] = mapped_column(Float)
    alert_late_ms: Mapped[float | None] = mapped_column(Float)
    data_age_ms: Mapped[float | None] = mapped_column(Float)

    def dict(self):
        return {c.name: getattr(self, c.name) for c in self.__table__.columns}


class ReplayRow(Base):
    """One historical replay. `key` covers prices, settings and code, so the same replay is stored once."""
    __tablename__ = "replay_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    created: Mapped[float] = mapped_column(Float)
    origin: Mapped[str] = mapped_column(String(10))            # auto (agent start) or manual (command)
    instrument: Mapped[str] = mapped_column(String(80), index=True)
    source: Mapped[str] = mapped_column(String(120))
    tier: Mapped[str] = mapped_column(String(20))
    config: Mapped[dict] = mapped_column(JSON)
    prices: Mapped[int] = mapped_column(Integer)
    first_ts: Mapped[float] = mapped_column(Float)
    last_ts: Mapped[float] = mapped_column(Float)
    data_sha: Mapped[str] = mapped_column(String(64))
    code_sha: Mapped[str] = mapped_column(String(64))
    trades_sha: Mapped[str] = mapped_column(String(64))
    stats: Mapped[dict] = mapped_column(JSON)
    model: Mapped[dict] = mapped_column(JSON)
    walk_forward: Mapped[dict | None] = mapped_column(JSON)
    trades: Mapped[list] = mapped_column(JSON)                 # [signal time, direction, result, profit per stake]
    checked: Mapped[float | None] = mapped_column(Float)
    check_ok: Mapped[bool | None] = mapped_column(Boolean)
    check_note: Mapped[str] = mapped_column(String(300), default="")


class ReplayData(Base):
    """The exact prices of a replay, compressed. Kept apart so provider limits can erase them."""
    __tablename__ = "replay_data"
    run_id: Mapped[int] = mapped_column(ForeignKey("replay_runs.id"), primary_key=True)
    blob: Mapped[bytes] = mapped_column(LargeBinary)
    expires: Mapped[float | None] = mapped_column(Float)


class DeliveryRow(Base):
    """One attempt to deliver one alert on one channel, with the service's own receipt."""
    __tablename__ = "deliveries"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[float] = mapped_column(Float)
    kind: Mapped[str] = mapped_column(String(12))
    signal_id: Mapped[int | None] = mapped_column(Integer)
    channel: Mapped[str] = mapped_column(String(10))
    ok: Mapped[bool] = mapped_column(Boolean)
    tries: Mapped[int] = mapped_column(Integer)
    latency_ms: Mapped[float] = mapped_column(Float)
    receipt: Mapped[str] = mapped_column(String(80), default="")
    error: Mapped[str] = mapped_column(String(200), default="")


class Store:
    def __init__(self, url: str, recover: bool = True):
        """recover=False: open beside a running agent without closing its session or signals."""
        self.engine = create_engine(url, connect_args={"check_same_thread": False} if url.startswith("sqlite") else {})
        Base.metadata.create_all(self.engine)
        if not recover:
            return
        with self._s() as s:        # anything left open by a crash can never be settled honestly
            s.execute(update(SignalRow).where(SignalRow.status.in_(OPEN))
                      .values(status="VOID", status_reason="Application stopped before the outcome was known"))
            s.execute(update(SessionRow).where(SessionRow.ended.is_(None)).values(ended=time.time()))
            s.commit()

    def _s(self):
        return Session(self.engine, expire_on_commit=False)

    def start_session(self, profile: str) -> int:
        with self._s() as s:
            r = SessionRow(profile=profile[:60], started=time.time())
            s.add(r)
            s.commit()
            return r.id

    def end_session(self, sid: int) -> None:
        with self._s() as s:
            s.execute(update(SessionRow).where(SessionRow.id == sid).values(ended=time.time()))
            s.commit()

    def add(self, **kw) -> int:
        with self._s() as s:
            r = SignalRow(**kw)
            s.add(r)
            s.commit()
            return r.id

    def set(self, sid: int, **kw) -> None:
        with self._s() as s:
            s.execute(update(SignalRow).where(SignalRow.id == sid).values(**kw))
            s.commit()

    def purge_prices(self, now: float | None = None) -> int:
        """Erase provider prices whose permitted retention has ended. Outcomes are kept."""
        with self._s() as s:
            n = s.execute(update(SignalRow).where(SignalRow.price_expires < (now or time.time()))
                          .values(signal_price=None, entry_price=None, exit_price=None, price_expires=None)).rowcount
            s.execute(delete(ReplayData).where(ReplayData.expires < (now or time.time())))
            s.commit()
            return n

    # ---- saved replays and delivery log ----

    def save_replay(self, row: dict, blob: bytes, expires: float | None, keep_auto: int) -> tuple[int, bool]:
        """Returns (id, True if new). Old automatic runs keep their results but lose their prices."""
        with self._s() as s:
            if old := s.scalar(select(ReplayRow).where(ReplayRow.key == row["key"])):
                if not s.get(ReplayData, old.id):
                    s.add(ReplayData(run_id=old.id, blob=blob, expires=expires))
                    s.commit()
                return old.id, False
            r = ReplayRow(created=time.time(), **row)
            s.add(r)
            s.flush()
            s.add(ReplayData(run_id=r.id, blob=blob, expires=expires))
            s.flush()
            stale = s.scalars(select(ReplayRow.id).where(ReplayRow.origin == "auto")
                              .order_by(ReplayRow.id.desc()).offset(keep_auto).limit(10_000)).all()
            if stale:
                s.execute(delete(ReplayData).where(ReplayData.run_id.in_(stale)))
            s.commit()
            return r.id, True

    def replays(self, limit: int = 20) -> list[dict]:
        with self._s() as s:
            rows = s.execute(select(ReplayRow, ReplayData.run_id).outerjoin(ReplayData)
                             .order_by(ReplayRow.id.desc()).limit(limit)).all()
            return [{c.name: getattr(r, c.name) for c in r.__table__.columns if c.name not in ("trades", "walk_forward")}
                    | {"rerunnable": d is not None} for r, d in rows]

    def replay(self, rid: int) -> tuple[dict, bytes | None] | None:
        with self._s() as s:
            r, d = s.get(ReplayRow, rid), s.get(ReplayData, rid)
            return ({c.name: getattr(r, c.name) for c in r.__table__.columns}, d.blob if d else None) if r else None

    def mark_replay(self, rid: int, ok: bool, note: str):
        with self._s() as s:
            s.execute(update(ReplayRow).where(ReplayRow.id == rid)
                      .values(checked=time.time(), check_ok=ok, check_note=note[:300]))
            s.commit()

    def add_delivery(self, **kw):
        with self._s() as s:
            s.add(DeliveryRow(**kw))
            s.commit()

    def deliveries(self, limit: int = 20) -> list[dict]:
        with self._s() as s:
            return [{c.name: getattr(r, c.name) for c in r.__table__.columns}
                    for r in s.scalars(select(DeliveryRow).order_by(DeliveryRow.id.desc()).limit(limit))]

    def recent_shown(self, instrument: str, source: str, strategy: str, interval: int, last: int = 200):
        """(percentages, wins) among this feed's last `last` results. Results without a percentage push old ones out,
        so a switched-off model gets a fresh chance later."""
        q = select(SignalRow.probability, SignalRow.status).where(
            SignalRow.instrument == instrument, SignalRow.source == source, SignalRow.strategy == strategy,
            SignalRow.interval == interval, SignalRow.status.in_(("WIN", "LOSS"))).order_by(SignalRow.id.desc()).limit(last)
        with self._s() as s:
            rows = [r for r in reversed(s.execute(q).all()) if r[0] is not None]
        return [r[0] for r in rows], [r[1] == "WIN" for r in rows]

    def signals(self, limit=100, session_id=None) -> list[dict]:
        q = select(SignalRow).order_by(SignalRow.id.desc()).limit(limit)
        if session_id:
            q = q.where(SignalRow.session_id == session_id)
        with self._s() as s:
            return [r.dict() for r in s.scalars(q)]

    def training_rows(self, instrument: str, strategy: str, interval: int, horizon: float,
                      source: str | None = None) -> list[SignalRow]:
        """source: the same pair from another broker is a different price series and is never mixed in."""
        q = select(SignalRow).where(SignalRow.instrument == instrument, SignalRow.strategy == strategy,
                                    SignalRow.interval == interval, SignalRow.status.in_(("WIN", "LOSS")))
        if source:
            q = q.where(SignalRow.source == source)
        with self._s() as s:
            return [r for r in s.scalars(q) if abs(r.expiry_at - r.signal_ts - horizon) < 0.5]

    def performance(self, session_id: int) -> dict:
        with self._s() as s:
            rows = list(s.scalars(select(SignalRow).where(SignalRow.session_id == session_id).order_by(SignalRow.id)))
        out = stats(rows)
        for key in ("instrument_name", "strategy", "rule"):
            g = defaultdict(list)
            for r in rows:
                g[f"{r.instrument_name} [{r.tier}]" if key == "instrument_name" else getattr(r, key)].append(r)
            out["by_" + key] = {k: stats(v) for k, v in g.items()}
        return out

    def live_calibration(self) -> dict:
        """How the percentages actually shown to the user turned out."""
        import numpy as np
        with self._s() as s:
            rows = list(s.execute(select(SignalRow.probability, SignalRow.status).where(
                SignalRow.probability.is_not(None), SignalRow.status.in_(("WIN", "LOSS")))))
        if len(rows) < 30:
            return {"n": len(rows), "enough": False}
        p, y = np.array([r[0] for r in rows]), np.array([r[1] == "WIN" for r in rows], float)
        e, t = ece(p, y)
        return {"n": len(rows), "enough": True, "brier": float(((p - y) ** 2).mean()), "ece": e, "bins": t}

    def leaderboard(self, min_trades: int) -> dict:
        """Finished sessions only. Ranked by the lower 95% bound of the win rate minus break-even,
        so a lucky short run cannot top the table. Data tiers and settlement rules never share a row."""
        q = select(SignalRow, SessionRow.profile).join(SessionRow).where(
            SessionRow.ended.is_not(None), SignalRow.status.in_(RESOLVED))
        g = defaultdict(list)
        with self._s() as s:
            for r, prof in s.execute(q):
                g[(prof, r.instrument_name, r.tier, r.strategy, r.rule)].append(r)
        ranked, waiting = [], []
        for (prof, inst, tier, strat, rule), rows in g.items():
            st = stats(rows)
            be = sum(1 / (1 + r.payout) for r in rows) / len(rows)
            row = {"profile": prof, "instrument": inst, "tier": tier, "strategy": strat, "rule": rule,
                   "trades": st["wins"] + st["losses"], "win_rate": st["win_rate"], "pnl": st["pnl"],
                   "score": st["ci95"][0] - be, "breakeven": be}
            (ranked if row["trades"] >= min_trades else waiting).append(row)
        ranked.sort(key=lambda r: -r["score"])
        return {"ranked": ranked, "not_ranked": waiting, "min_trades": min_trades,
                "metric": "Lower 95% bound of win rate minus break-even win rate"}


def stats(rows) -> dict:
    c = defaultdict(int)
    pnl = peak = dd = 0.0
    streak = best = worst = 0
    curve = []
    for r in rows:
        c[r.status] += 1
        if r.status not in RESOLVED:
            continue
        pnl += r.pnl or 0
        peak = max(peak, pnl)
        dd = max(dd, peak - pnl)
        curve.append(round(pnl, 2))
        if r.status == "WIN":
            streak = max(streak, 0) + 1
        elif r.status == "LOSS":
            streak = min(streak, 0) - 1
        best, worst = max(best, streak), min(worst, streak)
    n = c["WIN"] + c["LOSS"]
    return {"total": len(rows), "wins": c["WIN"], "losses": c["LOSS"], "ties": c["TIE"],
            "unresolved": sum(c[k] for k in OPEN), "cancelled": c["CANCELLED"], "suppressed": c["SUPPRESSED"],
            "void": c["VOID"], "win_rate": c["WIN"] / n if n else None, "ci95": list(wilson(c["WIN"], n)),
            "pnl": round(pnl, 2), "max_drawdown": round(dd, 2), "streak": streak, "best_streak": best,
            "worst_streak": -worst, "curve": curve[-200:], "pnl_type": "SIMULATED (paper trading, no real money)"}
