"""Pure, deterministic hypothetical long-position lifecycle.

No broker calls, persistence, market feeds, or order execution.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from math import isfinite


@dataclass(frozen=True)
class PaperPosition:
    symbol: str
    quantity: int
    entry_price: float
    initial_stop: float
    current_stop: float
    target: float
    status: str = "OPEN"
    exit_price: float | None = None
    exit_reason: str | None = None

    def __post_init__(self):
        if not self.symbol or not self.symbol.replace(".", "").replace("-", "").isalnum():
            raise ValueError("Invalid symbol")
        if type(self.quantity) is not int or self.quantity < 1:
            raise ValueError("Invalid whole-share quantity")
        if not all(isfinite(v) for v in (self.entry_price, self.initial_stop, self.current_stop, self.target)):
            raise ValueError("Non-finite position prices")
        if not 0 < self.initial_stop <= self.current_stop < self.entry_price < self.target:
            raise ValueError("Invalid long-position price levels")
        if self.status not in ("OPEN", "CLOSED"):
            raise ValueError("Invalid position status")
        if self.status == "CLOSED" and (self.exit_price is None or not isfinite(self.exit_price) or self.exit_price <= 0 or not self.exit_reason):
            raise ValueError("Closed positions require valid exit details")
        if self.status == "OPEN" and (self.exit_price is not None or self.exit_reason is not None):
            raise ValueError("Open positions cannot have exits")


def open_paper_position(*, symbol, quantity, entry_price, stop, target,
                        max_risk_dollars, max_notional_dollars):
    """Validate a user-specified hypothetical long position against risk caps."""
    numbers = (entry_price, stop, target, max_risk_dollars, max_notional_dollars)
    if not all(isinstance(x, (int, float)) and isfinite(x) for x in numbers):
        raise ValueError("Invalid numeric inputs")
    if max_risk_dollars <= 0 or max_notional_dollars <= 0:
        raise ValueError("Risk budgets must be positive")
    position = PaperPosition(symbol.upper(), quantity, entry_price, stop, stop, target)
    if (entry_price - stop) * quantity > max_risk_dollars:
        raise ValueError("Position exceeds planned risk budget")
    if entry_price * quantity > max_notional_dollars:
        raise ValueError("Position exceeds notional budget")
    return position


def evaluate_paper_candle(position: PaperPosition, *, opening, high, low, closing):
    """Evaluate one subsequent OHLC bar; stop wins intrabar ties.

    Gap through stop or target is filled at opening price; actual hypothetical
    losses can exceed planned initial risk. Never use the bar to create entry.
    """
    if position.status != "OPEN":
        raise ValueError("Cannot update a closed position")
    values = (opening, high, low, closing)
    if not all(isinstance(v, (int, float)) and isfinite(v) for v in values):
        raise ValueError("Non-finite candle")
    if min(values) <= 0 or high < max(opening, closing) or low > min(opening, closing):
        raise ValueError("Invalid candle geometry")
    price = reason = None
    if opening <= position.current_stop:
        price, reason = opening, "STOP_GAP"
    elif opening >= position.target:
        price, reason = opening, "TARGET_GAP"
    elif low <= position.current_stop:
        price, reason = position.current_stop, "STOP"
    elif high >= position.target:
        price, reason = position.target, "TARGET"
    if reason is None:
        return position
    return replace(position, status="CLOSED", exit_price=price, exit_reason=reason)


def close_paper_position(position: PaperPosition, *, exit_price: float):
    """Manually close a hypothetical position at a supplied simulated price."""
    if position.status != "OPEN" or not isinstance(exit_price, (int, float)) or not isfinite(exit_price) or exit_price <= 0:
        raise ValueError("Invalid manual close")
    return replace(position, status="CLOSED", exit_price=exit_price, exit_reason="MANUAL")


def paper_position_summary(position: PaperPosition):
    data = asdict(position)
    data["mode"] = "SIMULATION_ONLY"
    data["broker_orders_enabled"] = False
    data["planned_initial_risk"] = round((position.entry_price - position.initial_stop) * position.quantity, 4)
    if position.status == "CLOSED":
        pnl = (position.exit_price - position.entry_price) * position.quantity
        data["gross_pnl"] = round(pnl, 4)
        data["gross_r"] = round(pnl / data["planned_initial_risk"], 6)
    else:
        data["gross_pnl"] = None
        data["gross_r"] = None
    return data
