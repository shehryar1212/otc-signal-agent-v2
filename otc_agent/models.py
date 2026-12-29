from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum


class Tier(str, Enum):
    """What kind of data this is. Shown everywhere; never mixed in statistics."""
    BROKER_OTC = "BROKER_OTC"          # OTC feed straight from the broker (none available today)
    OTC_RELAY = "BROKER_OTC_RELAY"     # a broker's OTC prices passed on by an unaffiliated third party
    OTC_INDEPENDENT = "INDEPENDENT_OTC"  # OTC prices made by a data vendor; no broker trades on them
    BROKER_LIVE = "BROKER_LIVE"        # real broker feed that is NOT an OTC currency pair
    FOREX = "FOREX_NOT_OTC"            # ordinary forex
    SIMULATED = "SIMULATED"            # generated prices


class Rule(str, Enum):
    """How a paper trade is settled."""
    BROKER = "BROKER_CONTRACT_RULE"    # broker quotes this exact contract; its rules are applied
    SIMULATED = "SIMULATED_RULE"       # no such contract; our own fixed-expiry rule


@dataclass(slots=True)
class Tick:
    ts: float                 # source timestamp, epoch seconds
    price: float
    recv: float = 0.0         # local wall clock on receipt
    mono: float = 0.0         # local monotonic clock on receipt


@dataclass(slots=True)
class Candle:
    start: float
    interval: int
    open: float
    high: float
    low: float
    close: float
    ticks: int = 1
    complete: bool = True     # False when we joined mid-candle or lost the feed during it
    filled: bool = False      # no trades in this bucket: previous close carried forward
    segment: int = 0          # increases whenever continuity is broken

    @property
    def end(self) -> float:
        return self.start + self.interval

    def dict(self):
        return asdict(self)


@dataclass
class Instrument:
    id: str
    name: str
    tier: Tier
    source: str
    symbol: str
    digits: int = 5
    available: bool = True
    note: str = ""
    is_open: bool = True
    min_duration_s: float | None = None
    requested: bool = False   # one of the two instruments the client asked for

    def dict(self):
        d = asdict(self)
        d["tier"] = self.tier.value
        return d


@dataclass
class Contract:
    """Terms used to settle paper trades."""
    rule: Rule
    payout: float             # profit per 1.0 staked when the trade wins
    tie: str                  # "LOSS" or "REFUND"
    note: str = ""

    @property
    def breakeven(self) -> float:
        return 1.0 / (1.0 + self.payout)


@dataclass
class ClockEstimate:
    """Bounds (server clock - local clock) from replies that carry whole-second timestamps.

    A reply stamped S was produced while the server clock was in [S, S+1), so every
    reply narrows the interval. Intersecting several gives sub-second precision.
    """
    lo: float = -1e18
    hi: float = 1e18
    rtt: float = 0.0
    samples: int = 0

    def add(self, sent: float, recv: float, server_second: int) -> None:
        lo, hi = server_second - recv, server_second + 1 - sent
        nlo, nhi = max(self.lo, lo), min(self.hi, hi)
        if nlo > nhi:                       # local clock stepped: start again
            nlo, nhi, self.samples = lo, hi, 0
        self.lo, self.hi = nlo, nhi
        self.rtt = recv - sent
        self.samples += 1

    @classmethod
    def exact(cls):
        return cls(lo=0.0, hi=0.0, samples=1)

    @property
    def offset(self) -> float:
        return (self.lo + self.hi) / 2 if self.samples else 0.0

    @property
    def uncertainty(self) -> float:
        return (self.hi - self.lo) / 2 if self.samples else float("inf")
