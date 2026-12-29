"""Market-data adapter interface. Strategy code never touches a broker directly.

To add a broker: subclass MarketDataAdapter, implement instruments() and _session(),
and register it in Agent.build_adapters(). Nothing else changes.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import AsyncIterator, Callable

from ..models import ClockEstimate, Contract, Instrument, Rule, Tick

log = logging.getLogger("otc.feed")


class FeedError(Exception):
    """Recoverable feed problem: the adapter reconnects."""


class FatalFeedError(Exception):
    """Retrying cannot help, e.g. the symbol does not exist."""


class MarketDataAdapter:
    name = "base"
    prices_storable = True      # False when the provider's terms forbid keeping its prices

    def __init__(self, settings):
        self.s = settings
        self.clock = ClockEstimate()
        self.reconnects = 0

    async def instruments(self) -> list[Instrument]:
        raise NotImplementedError

    async def history(self, inst: Instrument) -> tuple[list[float], list[float]]:
        """Recent (timestamps, prices), oldest first. Empty when unsupported."""
        return [], []

    async def contract(self, inst: Instrument, expiry_s: float) -> Contract:
        return Contract(Rule.SIMULATED, self.s.sim_payout, "REFUND",
                        "Simulated fixed-expiry rule; payout is an assumption, not a broker quote")

    def _session(self, inst: Instrument) -> AsyncIterator[Tick]:
        """One connection. Yields ticks until it ends or raises."""
        raise NotImplementedError

    def server_now(self) -> float:
        return time.time() + self.clock.offset

    async def run(self, inst: Instrument, on_tick: Callable, on_status: Callable) -> None:
        """Stream forever, reconnecting with exponential backoff and jitter."""
        attempt = 0
        while True:
            on_status("CONNECTING", f"Connecting to {self.name}")
            session = self._session(inst)
            try:
                while True:
                    try:
                        tick = await asyncio.wait_for(anext(session), self.s.reconnect_after_s)
                    except asyncio.TimeoutError:
                        raise FeedError(f"no ticks for {self.s.reconnect_after_s:.0f}s") from None
                    except StopAsyncIteration:
                        raise FeedError("connection closed") from None
                    if attempt >= 0:
                        on_status("CONNECTED", f"Streaming {inst.name}")
                        attempt = -1
                    on_tick(tick)
            except asyncio.CancelledError:
                raise
            except FatalFeedError as e:
                on_status("UNAVAILABLE", str(e))
                return
            except Exception as e:
                attempt = max(attempt, 0) + 1
                self.reconnects += 1
                cap = min(self.s.backoff_max_s, self.s.backoff_base_s * 2 ** (attempt - 1))
                delay = cap * random.uniform(0.7, 1.0)
                log.warning("%s feed lost: %s; retry in %.1fs", self.name, e, delay)
                on_status("DISCONNECTED", f"{e or type(e).__name__}. Retrying in {delay:.0f}s")
                await asyncio.sleep(delay)
            finally:
                await session.aclose()
