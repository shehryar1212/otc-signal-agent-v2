"""Settlement rules, shared by live paper trading and backtesting."""
from __future__ import annotations

from .models import Contract

ENTRY_MAX_DELAY_S = 4.0


def settle(direction: int, entry: float, exit_: float, k: Contract) -> tuple[str, float]:
    """Returns (WIN | LOSS | TIE, profit per 1.0 staked)."""
    move = (exit_ - entry) * direction
    if move > 0:
        return "WIN", k.payout
    if move == 0 and k.tie == "REFUND":
        return "TIE", 0.0
    return "LOSS", -1.0
