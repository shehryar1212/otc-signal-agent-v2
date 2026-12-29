"""The live agent: feed -> candles -> signal -> countdown -> entry -> settlement -> recalibration."""
from __future__ import annotations

import asyncio
import bisect
import logging
import time
from collections import deque

import numpy as np

from .adapters.base import MarketDataAdapter
from .adapters.deriv import DerivAdapter
from .adapters.otcharts import OTChartsAdapter
from .adapters.quotc import QuotcAdapter
from .adapters.simulated import SimulatedAdapter
from . import replay
from .backtest import summarise
from .candles import CandleEngine, TickValidator
from .config import INTERVALS, Settings
from .confidence import ConfidenceModel, drift
from .models import Contract, Instrument, Rule, Tick, Tier
from .notify import Notifier
from .paper import ENTRY_MAX_DELAY_S, settle
from .store import Store
from .strategies import WARMUP, WINDOW, compute, make, vector

log = logging.getLogger("otc.engine")

# The two instruments the client asked for. They stay locked until a configured provider lists them.
UNLOCK = " Add an OTCharts key to unlock it (docs/PROVIDERS.md)."
REQUESTED = [
    Instrument("otc:EURUSD", "EUR/USD OTC", Tier.BROKER_OTC, "none", "", available=False, requested=True,
               note="No broker offers an official feed for this pair." + UNLOCK),
    Instrument("otc:USDBRL", "USD/BRL OTC", Tier.BROKER_OTC, "none", "", available=False, requested=True,
               note="No broker offers an official feed for this pair." + UNLOCK),
]


class Agent:
    def __init__(self, settings: Settings, store: Store | None = None, notifier: Notifier | None = None,
                 adapters: list[MarketDataAdapter] | None = None):
        self.s = settings
        self.store = store or Store(settings.db_url)
        self.notifier = notifier or Notifier(settings)
        if self.notifier.on_delivery is None:
            self.notifier.on_delivery = self._delivered
        self.adapters = adapters if adapters is not None else self.build_adapters()
        self.catalog: dict[str, tuple[Instrument, MarketDataAdapter | None]] = {i.id: (i, None) for i in REQUESTED}
        self.adapter_errors: dict[str, str] = {}
        self.strategy = make(settings.strategy, settings.strategy_params)
        self.listeners: set[asyncio.Queue] = set()
        self.session_id = self.store.start_session(settings.profile)
        self.profile = settings.profile
        self.tasks: list[asyncio.Task] = []
        self.bg: set[asyncio.Task] = set()
        self.alert_late_ms: deque = deque(maxlen=1000)
        self.compute_ms: deque = deque(maxlen=1000)
        self.inst: Instrument | None = None
        self.adapter: MarketDataAdapter | None = None
        self.switch_lock = asyncio.Lock()
        self._reset()

    def build_adapters(self):
        s = self.s
        return [SimulatedAdapter(s)] + [a(s) for a, on in (
            (DerivAdapter, s.deriv_enabled), (OTChartsAdapter, s.otcharts_key), (QuotcAdapter, s.quotc_key)) if on]

    def _delivered(self, **row):
        self.store.add_delivery(**row)
        self.emit("delivery")

    def _reset(self):
        s = self.s
        self.engines = {i: CandleEngine(i, s.candle_grace_s, s.max_flat_fill) for i in INTERVALS}
        self.validator = TickValidator()
        self.status, self.status_detail, self.stale = "IDLE", "", True
        self.last_tick: Tick | None = None
        self.price: float | None = None
        self.recent_ticks: deque = deque(maxlen=2000)
        self.feed_ms: deque = deque(maxlen=500)
        self.active: dict | None = None         # the one signal between creation and settlement
        self.active_mono = 0.0
        self.countdown: asyncio.Task | None = None
        self.contract = Contract(Rule.SIMULATED, s.sim_payout, "REFUND")
        self.model = ConfidenceModel()
        self.model_state = "IDLE"
        self.history_rows: list[dict] = []
        self.history_stats: dict | None = None
        self.replay_id: int | None = None
        self.unseen = 0
        self.last_eval = "Waiting for data"
        self.exit_tick: Tick | None = None

    # ---- lifecycle -------------------------------------------------------------------------

    async def start(self):
        self.store.purge_prices()
        self.notifier.start()
        self.tasks = [asyncio.create_task(self._watchdog()), asyncio.create_task(self._housekeeping())]
        await self.refresh_catalog(only=SimulatedAdapter)
        want = self.s.instrument
        if want in self.catalog and self.catalog[want][1]:
            await self.switch(want)
            self._bg(self.refresh_catalog())
        else:                                   # broker instrument: discover first, never substitute silently
            await self.refresh_catalog()
            if want in self.catalog and self.catalog[want][1]:
                await self.switch(want)
            else:
                self.status = "UNAVAILABLE"
                self.status_detail = f"{want} is not available. Choose another feed."

    async def stop(self):
        self._drop_active("Application stopped")
        for t in [*self.tasks, *self.bg, getattr(self, "feed", None), self.countdown]:
            if t:
                t.cancel()
        self.store.end_session(self.session_id)
        await self.notifier.stop()

    def _bg(self, coro):
        t = asyncio.create_task(coro)
        self.bg.add(t)
        t.add_done_callback(self._bg_done)
        return t

    def _bg_done(self, t):
        self.bg.discard(t)
        if not t.cancelled() and t.exception():
            log.error("background task failed", exc_info=t.exception())

    async def refresh_catalog(self, only=None):
        for a in self.adapters:
            if only and not isinstance(a, only):
                continue
            try:
                for i in await a.instruments():
                    self.catalog[i.id] = (i, a)
                    if self.inst and self.inst.id == i.id:
                        self.inst = i
                self.adapter_errors.pop(a.name, None)
            except Exception as e:
                self.adapter_errors[a.name] = f"{type(e).__name__}: {e}"[:200]
                log.warning("%s: cannot list instruments: %s", a.name, self.adapter_errors[a.name])
        self.emit("catalog")

    async def switch(self, instrument_id: str):
        async with self.switch_lock:
            inst, adapter = self.catalog.get(instrument_id, (None, None))
            if not inst:
                raise KeyError(instrument_id)
            if not adapter or not inst.available:
                raise PermissionError(inst.note)
            self._drop_active("Instrument was switched")
            if getattr(self, "feed", None):
                self.feed.cancel()
                await asyncio.gather(self.feed, return_exceptions=True)
            self._reset()
            self.inst, self.adapter = inst, adapter
            self.feed = asyncio.create_task(self._run_feed(inst, adapter))
        self.emit("switched")

    async def _run_feed(self, inst, adapter):
        self.status, self.status_detail = "CONNECTING", "Loading recent history"
        loader = asyncio.create_task(self._load(inst, adapter))
        try:
            await adapter.run(inst, self._on_tick, self._on_status)
        finally:
            loader.cancel()

    async def _load(self, inst, adapter):
        """Contract terms, recent history and the first model fit. Live candles run meanwhile."""
        s = self.s
        self.contract = await adapter.contract(inst, s.expiry_s)
        self.model_state = "TRAINING"
        try:
            for wait in (0, 5, 20, None):
                try:
                    ts, px = await adapter.history(inst)
                    break
                except Exception as e:
                    if wait is None:
                        self.model.reason = f"History could not be loaded ({type(e).__name__})"
                        return
                    await asyncio.sleep(wait)
            if len(ts) > 200:
                self._seed(ts, px)
                cfg = replay.config(s, self.strategy, self.contract, getattr(adapter, "history_resolution_s", None))
                self.history_rows = await asyncio.to_thread(replay.replay_rows, ts, px, cfg)
                self.history_stats = summarise(self.history_rows, self.contract)
                if s.save_replays:
                    self._bg(self._save_replay(inst, adapter, ts, px, cfg, self.history_rows))
            await self._train()
        finally:
            if self.model_state == "TRAINING":
                self.model_state = "IDLE"
            self.emit("model")

    def _seed(self, ts, px):
        """Rebuild recent candles so signals can start without a fresh warm-up.

        Only used if live ticks continue directly from the history.
        """
        live = [t for t in self.recent_ticks if t.ts > ts[-1]]
        for i in self.engines:
            e = CandleEngine(i, self.s.candle_grace_s, self.s.max_flat_fill)
            k = bisect.bisect_left(ts, ts[-1] - i * (WINDOW + 60))
            for t, p in zip(ts[k:], px[k:]):
                e.on_tick(t, p)
            for t in live:
                e.on_tick(t.ts, t.price)
            self.engines[i] = e

    async def _save_replay(self, inst, adapter, ts, px, cfg, rows):
        row, blob = await asyncio.to_thread(replay.build, ts, px, cfg, inst.id, inst.source, inst.tier.value, "auto", rows)
        rid, _ = self.store.save_replay(row, blob, self.price_expiry(adapter), self.s.keep_replay_data)
        if self.inst is inst:
            self.replay_id = rid
        self.emit("replay")

    def price_expiry(self, adapter) -> float | None:
        return None if adapter.prices_storable else time.time() + self.s.broker_price_retention_h * 3600

    async def _train(self):
        horizon = self.s.entry_lead_s + self.s.expiry_s
        rows = [(r["ts"], r["x"], r["result"] == "WIN") for r in self.history_rows if r["result"] != "TIE"]
        live = self.store.training_rows(self.inst.id, self.strategy.name, self.s.candle_seconds, horizon, self.inst.source)
        seen = {r[0] for r in rows}
        rows += [(r.signal_ts, r.features, r.status == "WIN") for r in live if r.signal_ts not in seen]
        rows.sort(key=lambda r: r[0])
        if not rows:
            self.model = ConfidenceModel(reason="No resolved outcomes yet")
            return
        self.model = await asyncio.to_thread(
            ConfidenceModel.train, [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows], horizon,
            self.model.ready)
        self.model.trained_at = time.time()
        self.model.live_n = len(live)
        self.unseen = 0
        self._check_drift()
        self.emit("model")

    def _check_drift(self):
        """Switch percentages off when the ones already shown stop matching results."""
        if self.model.ready and (why := drift(*self.store.recent_shown(
                self.inst.id, self.inst.source, self.strategy.name, self.s.candle_seconds))):
            self.model.ready, self.model.reason = False, why
            log.warning("percentages switched off: %s", why)
            self.emit("model")

    # ---- feed ------------------------------------------------------------------------------

    def now(self) -> float:
        return self.adapter.server_now() if self.adapter else time.time()

    def data_age(self) -> float | None:
        return time.monotonic() - self.last_tick.mono if self.last_tick else None

    def _on_status(self, status, detail):
        changed, self.status, self.status_detail = status != self.status, status, detail
        if status in ("DISCONNECTED", "UNAVAILABLE"):
            self._interrupt(f"Feed disconnected: {detail}")
        if changed:
            log.info("%s: %s", status, detail)
            self.emit("status")

    def _interrupt(self, why):
        """Data continuity is lost: cancel what has not been entered and restart candles cleanly."""
        if not self.stale:
            self.stale = True
            for e in self.engines.values():
                e.mark_gap()
            self.emit("stale")
        if self.active and self.active["status"] in ("PENDING", "ALERTED"):
            self._finish("CANCELLED", why)

    def _on_tick(self, t: Tick):
        now = self.now()
        kind = self.validator.check(t, now)
        if kind in ("invalid", "duplicate"):
            return
        self.feed_ms.append((now - t.ts) * 1000)
        if now - t.ts > self.s.stale_after_s:           # delivered late: no use for live signals
            return
        if kind == "ok":
            self.last_tick, self.price = t, t.price
            self.recent_ticks.append(t)
            self.stale = False
        self._settle_on(t)
        for i, e in self.engines.items():
            for c in e.on_tick(t.ts, t.price):
                self._closed(i, c)

    async def _watchdog(self):
        while True:
            await asyncio.sleep(0.1)
            try:
                if not self.inst:
                    continue
                age, now = self.data_age(), self.now()
                if age is not None and not self.stale and age > self.s.stale_after_s:
                    self._interrupt(f"No price for {age:.0f}s")
                if not self.stale:
                    for i, e in self.engines.items():
                        for c in e.flush(now):
                            self._closed(i, c)
                a = self.active
                if a and a["status"] == "ENTERED" and now > a["expiry_at"] + 3:
                    self._resolve(now)
            except Exception:
                log.exception("watchdog")

    async def _housekeeping(self):
        while True:
            await asyncio.sleep(600)
            self.store.purge_prices()
            if self.adapter_errors:
                await self.refresh_catalog()

    # ---- signals ---------------------------------------------------------------------------

    def _closed(self, interval, candle):
        if interval == self.s.candle_seconds:
            self.emit("candle")
            self._evaluate(candle)

    def _evaluate(self, candle):
        t0, s = time.perf_counter(), self.s
        if self.active:
            self.last_eval = "Waiting for the current signal to finish"
            return
        if self.status != "CONNECTED" or self.stale:
            self.last_eval = "No signals while the data feed is interrupted"
            return
        if not candle.complete:
            self.last_eval = "Last candle was incomplete, so it was ignored"
            return
        delay = self.now() - candle.end
        if delay > s.max_signal_delay_s:
            self.last_eval = f"Candle arrived {delay:.1f}s late, so it was ignored"
            return
        run = self.engines[s.candle_seconds].run()
        if not run or run[-1] is not candle:
            return
        if len(run) <= WARMUP:
            self.last_eval = f"Warming up: {len(run)} of {WARMUP + 1} candles"
            return
        run = run[-WINDOW:]
        f = compute([c.open for c in run], [c.high for c in run], [c.low for c in run], [c.close for c in run])
        d = int(self.strategy.signals(f)[-1])
        if d == 0:
            self.last_eval = "NO SIGNAL: conditions are not strong enough"
            self.compute_ms.append((time.perf_counter() - t0) * 1000)
            return
        i = len(run) - 1
        x = vector(f, i, d)
        conf = self.model.score(x)
        ms = (time.perf_counter() - t0) * 1000
        self.compute_ms.append(ms)
        entry = candle.end + s.entry_lead_s
        keep = self.adapter.prices_storable
        row = dict(
            session_id=self.session_id, instrument=self.inst.id, instrument_name=self.inst.name,
            tier=self.inst.tier.value, source=self.inst.source, strategy=self.strategy.name,
            interval=s.candle_seconds, direction=d, signal_ts=candle.end, entry_at=entry,
            expiry_at=entry + s.expiry_s, status="PENDING", status_reason="",
            probability=conf["probability"], confidence_note=conf["label"],
            reasons=self.strategy.explain(f, i, d), features=x, rule=self.contract.rule.value,
            payout=self.contract.payout, stake=s.stake, signal_price=candle.close, compute_ms=ms,
            data_age_ms=self.data_age() * 1000,
            price_expires=None if keep else time.time() + s.broker_price_retention_h * 3600)
        deadline = time.monotonic() + (entry - self.now())
        row["id"] = self.store.add(**row)
        self.active = row | {"factors": conf["factors"], "confidence_reason": conf["reason"],
                             "atr": float(f["atr"][-1])}
        self.active_mono = deadline
        self.exit_tick = None
        self.last_eval = "Signal issued"
        self.countdown = asyncio.create_task(self._count_down(self.active, deadline))
        self.notifier.push("signal", self.active, data_age_ms=self.data_age() * 1000,
                           seconds_left=deadline - time.monotonic())
        self.emit("signal")

    def timing_problem(self) -> str | None:
        u = self.adapter.clock.uncertainty if self.adapter else float("inf")
        if u > self.s.max_clock_uncertainty_s:
            return f"Clock difference to the server is only known to ±{u:.1f}s"
        return None

    def _invalid(self, a) -> str | None:
        if self.status != "CONNECTED" or self.stale:
            return "Data feed interrupted"
        if abs(self.price - a["signal_price"]) > self.s.max_move_atr * a["atr"]:
            return "Price moved too far from the signal level"
        return None

    async def _count_down(self, a, deadline):
        """Monotonic clock throughout, so system clock changes cannot shift the countdown."""
        try:
            target = deadline - self.s.alert_before_s
            while (left := target - time.monotonic()) > 0:
                await asyncio.sleep(min(left, 0.25))
                if why := self._invalid(a):
                    return self._finish("CANCELLED", why)
            late = time.monotonic() - target
            self.alert_late_ms.append(late * 1000)
            why = self.timing_problem() or (
                f"Alert was {late * 1000:.0f} ms late" if late > self.s.max_alert_lateness_s else None)
            if why:
                return self._finish("SUPPRESSED", f"Timing not reliable: {why}")
            a["status"] = "ALERTED"
            self.emit("alert")                          # screen first, then network, then disk
            self.notifier.push("alert", a, deadline, data_age_ms=self.data_age() * 1000,
                               seconds_left=deadline - time.monotonic())
            self._save(a, status="ALERTED", alert_late_ms=late * 1000)
            while (left := deadline - time.monotonic()) > 0:
                await asyncio.sleep(min(left, 0.25))
                if why := self._invalid(a):
                    return self._finish("CANCELLED", why)
            if self.active is a and a["status"] == "ALERTED":
                a["status"] = "ENTERED"         # the entry price may already have arrived, so keep exit_tick
                self._save(a, status="ENTERED")
                self.emit("entered")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("countdown")
            self._finish("VOID", "Internal error during countdown")

    def _settle_on(self, t: Tick):
        a = self.active
        if not a:
            return
        if a.get("entry_price") is None:
            # Decided by source time, so a slightly early or late timer cannot change the price.
            if a["status"] in ("ALERTED", "ENTERED") and a["entry_at"] <= t.ts <= a["entry_at"] + ENTRY_MAX_DELAY_S:
                a["entry_price"], a["entry_ts"] = t.price, t.ts
                self._save(a, entry_price=t.price)
                self.exit_tick = t
            elif t.ts > a["entry_at"] + ENTRY_MAX_DELAY_S and a["status"] == "ENTERED":
                self._finish("VOID", "No price arrived at the entry time")
            return
        if t.ts <= a["expiry_at"]:
            if t.ts >= self.exit_tick.ts:
                self.exit_tick = t
        if t.ts >= a["expiry_at"]:
            self._resolve(t.ts)

    def _resolve(self, now):
        a, x = self.active, self.exit_tick
        if a.get("entry_price") is None or x is None:
            return self._finish("VOID", "No price arrived at the entry time")
        if x.ts <= a["entry_ts"] or a["expiry_at"] - x.ts > self.s.stale_after_s:
            return self._finish("VOID", "Feed was interrupted at expiry, so the outcome is unknown")
        res, unit = settle(a["direction"], a["entry_price"], x.price, self.contract)
        self._finish(res, "", exit_price=x.price, pnl=round(unit * a["stake"], 2))
        if res in ("WIN", "LOSS"):
            self._check_drift()
            self.unseen += 1
            if self.unseen >= self.s.recalibrate_every and self.model_state == "IDLE":
                self._bg(self._train())

    def _save(self, a, **kw):
        a.update(kw)
        self.store.set(a["id"], **kw)

    def _finish(self, status, reason, **kw):
        a, self.active = self.active, None
        if not a:
            return
        self._save(a, status=status, status_reason=reason, **kw)
        kind = {"CANCELLED": "cancelled", "SUPPRESSED": "suppressed"}.get(status, "result" if "pnl" in kw else None)
        if kind:
            self.notifier.push(kind, a)
        self.last_finished = a
        self.emit("finished")

    def _drop_active(self, why):
        if self.active:
            self._finish("VOID" if self.active["status"] == "ENTERED" else "CANCELLED", why)
        if self.countdown:
            self.countdown.cancel()

    # ---- sessions and views ----------------------------------------------------------------

    def new_session(self, profile: str) -> int:
        self._drop_active("Session ended")
        self.store.end_session(self.session_id)
        self.profile = profile
        self.session_id = self.store.start_session(profile)
        self.emit("session")
        return self.session_id

    def emit(self, event: str):
        for q in list(self.listeners):
            if q.qsize() < 200:
                q.put_nowait(event)

    def signal_view(self, a):
        if not a:
            return None
        hide = ("atr", "features", "entry_ts")
        return {k: v for k, v in a.items() if k not in hide} | {
            "entry_in_ms": (self.active_mono - time.monotonic()) * 1000 if a is self.active else None,
            "expiry_in_ms": (self.active_mono + self.s.expiry_s - time.monotonic()) * 1000 if a is self.active else None}

    def state(self) -> dict:
        def pct(d, q):
            return float(np.percentile(list(d), q)) if d else None
        age = self.data_age()
        clock = self.adapter.clock if self.adapter else None
        e = self.engines[self.s.candle_seconds]
        fresh = self.status == "CONNECTED" and not self.stale
        return {
            "instrument": self.inst.dict() if self.inst else None,
            "status": self.status, "status_detail": self.status_detail, "fresh": fresh,
            "price": self.price, "data_age_ms": age * 1000 if age is not None else None,
            "feed_delay_ms": pct(self.feed_ms, 50), "feed_delay_p95_ms": pct(self.feed_ms, 95),
            "clock_uncertainty_ms": clock.uncertainty * 1000 if clock and clock.samples else None,
            "timing_warning": self.timing_problem() if fresh else None,
            "forming": e.forming.dict() if e.forming else None,
            "candles_ready": len(e.run()), "candles_needed": WARMUP + 1, "note": self.last_eval,
            "signal": self.signal_view(self.active),
            "contract": {"rule": self.contract.rule.value, "payout": self.contract.payout,
                         "tie": self.contract.tie, "breakeven": self.contract.breakeven, "note": self.contract.note},
            "session": {"id": self.session_id, "profile": self.profile},
            "ticks": dict(self.validator.counts), "reconnects": self.adapter.reconnects if self.adapter else 0,
            "timing": {"alert_late_ms_p50": pct(self.alert_late_ms, 50), "alert_late_ms_max": pct(self.alert_late_ms, 100),
                       "alerts": len(self.alert_late_ms), "compute_ms_p95": pct(self.compute_ms, 95)},
            "notifications": self.notifier.summary(),
            "settings": {"candle_seconds": self.s.candle_seconds, "entry_lead_s": self.s.entry_lead_s,
                         "alert_before_s": self.s.alert_before_s, "expiry_s": self.s.expiry_s,
                         "strategy": self.strategy.name, "stake": self.s.stake},
        }

    def model_view(self) -> dict:
        return self.model.summary() | {"state": self.model_state, "history": self.history_stats,
                                       "replay_id": self.replay_id,
                                       "live_outcomes": getattr(self.model, "live_n", 0),
                                       "live_calibration": self.store.live_calibration()}

    def instruments(self) -> dict:
        return {"items": [i.dict() for i, _ in self.catalog.values()], "errors": self.adapter_errors}
