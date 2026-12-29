"""Optional Telegram, ntfy and webhook (e.g. n8n) alerts. Never blocks the signal engine.

Every attempt ends with a receipt from the service itself (Telegram message ID, ntfy message ID or HTTP
status), so "delivered" means the service accepted it, not only that we sent it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

log = logging.getLogger("otc.notify")
MAX_TRIES = 3


def clock(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M:%S UTC")


def message(kind: str, s: dict, data_age_ms: float | None = None, seconds_left: float | None = None) -> str:
    side = "UP / BUY" if s["direction"] > 0 else "DOWN / SELL"
    head = {"signal": "NEW SIGNAL", "alert": "ENTRY WINDOW OPENS SOON", "cancelled": "SIGNAL CANCELLED",
            "suppressed": "ALERT SUPPRESSED", "result": "RESULT"}[kind]
    label = {"SIMULATED": "SIMULATED PRICES", "FOREX_NOT_OTC": "ORDINARY FOREX, NOT OTC",
             "BROKER_OTC_RELAY": "BROKER OTC PRICES VIA A THIRD PARTY",
             "INDEPENDENT_OTC": "INDEPENDENT OTC, NOT A BROKER"}.get(s["tier"], "LIVE BROKER FEED")
    lines = [f"{head} #{s['id']}", f"{s['instrument_name']} ({label})", f"Direction: {side}"]
    if kind in ("signal", "alert"):
        lines += [f"Signal: {clock(s['signal_ts'])}", f"Entry: {clock(s['entry_at'])}"]
        if seconds_left is not None:
            lines.append(f"Countdown: {seconds_left:.1f}s when sent")
        p = s["probability"]
        lines.append(f"Confidence: {p:.0%} (calibrated)" if p is not None else f"Confidence: {s['confidence_note']}")
        lines.append("Why: " + "; ".join(s["reasons"]))
        if data_age_ms is not None:
            lines.append(f"Last price received {data_age_ms / 1000:.1f}s ago")
    if kind == "result":
        lines.append(f"{s['status']}, paper P&L {s['pnl']:+.2f}")
    elif s.get("status_reason"):
        lines.append(f"Reason: {s['status_reason']}")
    lines.append("Paper trading only. Not financial advice.")
    return "\n".join(lines)


@dataclass
class Receipt:
    channel: str
    ok: bool
    tries: int
    latency_ms: float
    receipt: str = ""
    error: str = ""             # never contains the request address, because Telegram's holds the token
    exc: Exception | None = None


def _json(r: httpx.Response) -> dict:
    try:
        d = r.json()
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _retry_after(e: Exception) -> float | None:
    """Seconds to wait before another try, or None when retrying is useless or could send it twice."""
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        return 0.5
    if isinstance(e, httpx.HTTPStatusError):
        r = e.response
        if r.status_code == 429:
            try:
                return float((_json(r).get("parameters") or {}).get("retry_after") or r.headers.get("retry-after") or 1)
            except ValueError:
                return 1.0
        if r.status_code >= 500:
            return 0.5
    return None


class Notifier:
    def __init__(self, settings, transport=None, on_delivery=None):
        self.s, self.q = settings, asyncio.Queue(maxsize=100)
        self.client = httpx.AsyncClient(timeout=8, transport=transport)
        self.on_delivery = on_delivery          # called with one dict per channel and message
        self.latency_ms: deque = deque(maxlen=200)
        self.sent = self.failed = 0
        self.last_error = ""
        self.task = None
        self.busy: set[asyncio.Task] = set()

    @property
    def telegram(self) -> bool:
        return bool(self.s.telegram_token and self.s.telegram_chat_id)

    @property
    def ntfy(self) -> bool:
        return bool(self.s.ntfy_topic)

    @property
    def channels(self) -> list[str]:
        return [n for n, on in (("telegram", self.telegram), ("ntfy", self.ntfy), ("webhook", self.s.webhook_url)) if on]

    @property
    def enabled(self) -> bool:
        return bool(self.channels)

    def start(self):
        self.task = asyncio.create_task(self._work())

    async def stop(self):
        for t in [self.task, *self.busy]:
            if t:
                t.cancel()
        await self.client.aclose()

    def push(self, kind: str, sig: dict, expires_mono: float | None = None, **extra):
        """expires_mono: drop the message rather than deliver a stale entry alert."""
        if not self.enabled:
            return
        try:
            self.q.put_nowait((kind, dict(sig), extra, time.monotonic(), expires_mono))
        except asyncio.QueueFull:
            self.failed += 1
            self.last_error = "queue full"

    async def _work(self):
        while True:                 # each message gets its own task, so a slow one cannot delay the next alert
            t = asyncio.create_task(self._handle(*await self.q.get()))
            self.busy.add(t)
            t.add_done_callback(self.busy.discard)

    async def _handle(self, kind, sig, extra, t0, exp):
        if exp and time.monotonic() > exp:
            self.failed += 1
            self.last_error = "alert dropped: entry window had already passed"
            return
        try:
            got = await self.deliver(message(kind, sig, **extra), kind, sig, exp)
        except Exception as e:
            self.failed += 1
            self.last_error = type(e).__name__
            log.warning("notification failed: %s", self.last_error)
            return
        if any(r.ok for r in got):
            self.sent += 1
            self.latency_ms.append((time.monotonic() - t0) * 1000)
        if bad := [r for r in got if not r.ok]:
            self.failed += 1
            self.last_error = bad[0].error.split(":")[0]
            log.warning("notification failed: %s", ", ".join(f"{r.channel} {r.error}" for r in bad))

    async def deliver(self, text: str, kind="test", sig=None, expires_mono: float | None = None) -> list[Receipt]:
        """Send on every configured channel at once. One failing channel never stops another."""
        out = await asyncio.gather(*(self._try(c, text, kind, sig, expires_mono) for c in self.channels))
        for r in out:
            if self.on_delivery:
                try:
                    self.on_delivery(ts=time.time(), kind=kind, signal_id=(sig or {}).get("id"), channel=r.channel,
                                     ok=r.ok, tries=r.tries, latency_ms=r.latency_ms, receipt=r.receipt, error=r.error)
                except Exception:
                    log.exception("delivery log")
        return out

    async def send(self, text: str, kind="test", sig=None) -> list[Receipt]:
        """Like deliver(), but raises if any channel failed."""
        out = await self.deliver(text, kind, sig)
        for r in out:
            if r.exc:
                raise r.exc
        return out

    async def _try(self, channel, text, kind, sig, exp) -> Receipt:
        t0, tries = time.monotonic(), 0
        while True:
            tries += 1
            try:
                got = await getattr(self, "_" + channel)(text, kind, sig)
                return Receipt(channel, True, tries, (time.monotonic() - t0) * 1000, str(got)[:80])
            except Exception as e:
                wait = _retry_after(e)
                late = exp and wait is not None and time.monotonic() + wait > exp
                if tries < MAX_TRIES and wait is not None and wait <= 30 and not late:
                    await asyncio.sleep(wait)
                    continue
                resp = getattr(e, "response", None)
                err = f"{type(e).__name__} {getattr(resp, 'status_code', '')}".strip()
                if resp is not None and (d := _json(resp).get("description") or _json(resp).get("error")):
                    err += f": {d}"
                return Receipt(channel, False, tries, (time.monotonic() - t0) * 1000, error=err[:200], exc=e)

    async def _telegram(self, text, kind, sig, **more):
        d = await self.telegram_call("sendMessage", chat_id=self.s.telegram_chat_id, text=text, **more)
        return f"message {d['message_id']}" if "message_id" in d else "accepted"

    async def _ntfy(self, text, kind, sig):
        title, _, body = text.partition("\n")
        r = await self.client.post(self.s.ntfy_url.rstrip("/") + "/", json={
            "topic": self.s.ntfy_topic, "title": title, "message": body or title,
            "priority": 5 if kind in ("alert", "test") else 4 if kind == "signal" else 3})
        r.raise_for_status()
        return f"message {_json(r).get('id', '?')}"

    async def _webhook(self, text, kind, sig):
        r = await self.client.post(self.s.webhook_url, json={"event": kind, "text": text, "signal": sig})
        r.raise_for_status()
        return f"HTTP {r.status_code}"

    # ---- proving that a message really arrived ----------------------------------------------

    async def telegram_call(self, method: str, http_timeout: float = 8, **body):
        r = await self.client.post(f"{self.s.telegram_api}/bot{self.s.telegram_token}/{method}", json=body,
                                   timeout=http_timeout)
        r.raise_for_status()
        return _json(r).get("result") or {}

    async def ntfy_stored(self, receipt: str) -> bool:
        """Read the topic back from the server and look for our message."""
        r = await self.client.get(f"{self.s.ntfy_url.rstrip('/')}/{self.s.ntfy_topic}/json", params={"poll": 1, "since": "10m"})
        r.raise_for_status()
        want = receipt.removeprefix("message ")
        return any(json.loads(x).get("id") == want for x in r.text.splitlines() if x.strip())

    async def telegram_confirm(self, wait_s: float = 60) -> float | None:
        """Send a message with a button and wait for the person to press it. Seconds taken, or None."""
        code = secrets.token_hex(8)
        t0 = time.monotonic()
        await self._telegram("OTC Signal Agent: press the button to confirm that alerts reach you.", "test", None,
                             reply_markup={"inline_keyboard": [[{"text": "I got it", "callback_data": code}]]})
        offset = None
        while (left := wait_s - (time.monotonic() - t0)) > 0:
            hold = int(min(10, max(1, left)))
            for u in await self.telegram_call("getUpdates", http_timeout=hold + 8, timeout=hold,
                                              allowed_updates=["callback_query"],
                                              **({"offset": offset} if offset else {})) or []:
                offset = u["update_id"] + 1
                cb = u.get("callback_query") or {}
                if cb.get("data") == code:
                    took = time.monotonic() - t0
                    await self.telegram_call("answerCallbackQuery", callback_query_id=cb["id"], text="Confirmed")
                    await self.telegram_call("getUpdates", timeout=0, offset=offset)    # mark it as read
                    return took
        return None

    def summary(self):
        l = sorted(self.latency_ms)
        return {"telegram": self.telegram, "ntfy": self.ntfy, "webhook": bool(self.s.webhook_url), "sent": self.sent,
                "failed": self.failed, "last_error": self.last_error, "median_ms": l[len(l) // 2] if l else None}
