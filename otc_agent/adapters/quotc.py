"""QUOTC: independently generated 24/7 OTC quotes over a WebSocket, with an API key.

Docs: https://quotc.net/en/api-documentation
These are the vendor's own prices. No broker settles trades on them, so they are labelled INDEPENDENT_OTC.
"""
from __future__ import annotations

import asyncio
import json
import time

import websockets

from ..models import ClockEstimate, Instrument, Tick, Tier
from .base import FatalFeedError, FeedError, MarketDataAdapter


class QuotcAdapter(MarketDataAdapter):
    name = "quotc"

    async def _open(self):
        """Connect and authenticate. Returns (socket, auth_ok message)."""
        ws = await websockets.connect(self.s.quotc_url, open_timeout=10, max_size=2 ** 22)
        try:
            await ws.send(json.dumps({"type": "auth", "token": self.s.quotc_key, "protocol": 2}))
            async with asyncio.timeout(12):
                while True:
                    m = json.loads(await ws.recv())
                    if m.get("type") == "auth_ok":
                        return ws, m
        except BaseException as e:
            await ws.close()
            if isinstance(e, websockets.ConnectionClosed):
                raise self._closed(e) from None
            raise

    @staticmethod
    def _closed(e: websockets.ConnectionClosed) -> Exception:
        if e.rcvd and e.rcvd.code == 1008:
            return FatalFeedError("QUOTC refused the key. Check that it is active and bound to this computer's public IP")
        return FeedError("connection closed by QUOTC")

    async def instruments(self):
        ws, m = await self._open()
        await ws.close()
        have = {s["symbol"]: s for s in m.get("symbols", [])}
        until = time.strftime("%d %b %Y", time.gmtime(m["expiresAt"])) if m.get("expiresAt") else "unknown"
        return [Instrument(f"quotc:{s}", f"{have[s].get('label', s)} OTC (QUOTC)", Tier.OTC_INDEPENDENT,
                           "QUOTC", s, int(have[s].get("digits", 5)),
                           note=f"OTC prices made by QUOTC. No broker trades on them. Key valid until {until}.")
                for s in map(str.strip, self.s.quotc_symbols.split(",")) if s in have]

    async def _session(self, inst):
        ws, _ = await self._open()
        rtt, ahead = None, None

        async def ping():
            for wait in (0, 0.3, 0.3):
                await asyncio.sleep(wait)
                await ws.send(json.dumps({"type": "ping", "timestamp": int(time.time() * 1000)}))
            while True:
                await asyncio.sleep(30)
                await ws.send(json.dumps({"type": "ping", "timestamp": int(time.time() * 1000)}))
        pinger = None
        try:
            await ws.send(json.dumps({"type": "subscribe", "symbols": [inst.symbol]}))
            pinger = asyncio.create_task(ping())
            while True:
                try:
                    raw = await ws.recv()
                except websockets.ConnectionClosed as e:
                    raise self._closed(e) from None
                wall, mono = time.time(), time.monotonic()
                m = json.loads(raw)
                if m.get("type") == "pong":
                    took = max(0.0, wall - m["timestamp"] / 1000)
                    rtt = took if rtt is None else min(rtt, took)
                    continue
                if m.get("symbol") != inst.symbol or "value" not in m or rtt is None:
                    continue
                ts = m["ts"] / 1000
                # The server sends no clock reply. A price stamped T cannot arrive before T, and the fastest
                # arrival was at most one round trip old, so that bounds the vendor's price clock.
                ahead = ts - wall if ahead is None else max(ahead, ts - wall)
                self.clock = ClockEstimate(lo=ahead, hi=ahead + rtt, rtt=rtt, samples=1)
                yield Tick(ts, float(m["value"]), wall, mono)
        finally:
            if pinger:
                pinger.cancel()
            await ws.close()
