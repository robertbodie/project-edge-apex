"""Pure paper-trade evaluation ledger, with no brokerage or order capabilities.

Only explicitly supplied hypothetical fills are accepted. No persistence.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite

from trade_validation import evaluate_closed_trades


@dataclass(frozen=True)
class PaperFill:
    symbol: str
    entry_price: float
    exit_price: float
    quantity: int
    initial_stop: float
    entry_cost: float = 0.0
    exit_cost: float = 0.0

    def __post_init__(self):
        if not self.symbol or not self.symbol.replace(".", "").replace("-", "").isalnum():
            raise ValueError("Invalid symbol")
        values = (self.entry_price, self.exit_price, self.initial_stop, self.entry_cost, self.exit_cost)
        if not all(isfinite(x) for x in values):
            raise ValueError("Non-finite paper fill")
        if min(self.entry_price, self.exit_price, self.initial_stop) <= 0:
            raise ValueError("Prices must be positive")
        if self.initial_stop >= self.entry_price:
            raise ValueError("Long stop must be below entry")
        if type(self.quantity) is not int or self.quantity < 1:
            raise ValueError("Quantity must be a positive whole number")
        if self.entry_cost < 0 or self.exit_cost < 0:
            raise ValueError("Costs must be nonnegative")


def evaluate_paper_fills(fills, *, min_trades=100):
    """Calculate realized hypothetical net P&L and R from closed long paper fills."""
    rows = []
    for fill in fills:
        if not isinstance(fill, PaperFill):
            raise ValueError("Expected PaperFill instances")
        gross = (fill.exit_price - fill.entry_price) * fill.quantity
        net = gross - fill.entry_cost - fill.exit_cost
        initial_risk = (fill.entry_price - fill.initial_stop) * fill.quantity
        rows.append({
            **asdict(fill),
            "gross_pnl": round(gross, 4),
            "net_pnl": round(net, 4),
            "initial_risk": round(initial_risk, 4),
            "net_r": round(net / initial_risk, 6),
        })
    report = evaluate_closed_trades([row["net_r"] for row in rows], min_trades=min_trades)
    return {
        "mode": "PAPER_EVALUATION_ONLY",
        "trading_enabled": False,
        "broker_orders_enabled": False,
        "closed_trade_count": len(rows),
        "total_net_pnl": round(sum(row["net_pnl"] for row in rows), 4),
        "closed_trades": rows,
        "validation": asdict(report),
        "caveat": "Manually supplied hypothetical fills, not broker-verified executions. No live or paper orders submitted.",
    }
