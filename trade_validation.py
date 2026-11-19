"""Pure, broker-independent EDGE Apex strategy validation metrics.

No broker calls, order submission, or automated trading capability.
Inputs are CLOSED trade outcomes expressed as net return on initial risk (R).
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from statistics import mean
from typing import Iterable


@dataclass(frozen=True)
class ValidationReport:
    trade_count: int
    win_rate: float | None
    expectancy_r: float | None
    total_r: float
    profit_factor: float | None
    max_drawdown_r: float
    status: str
    reasons: tuple[str, ...]


def evaluate_closed_trades(
    returns_r: Iterable[float],
    *,
    min_trades: int = 100,
    max_allowed_drawdown_r: float = 20.0,
) -> ValidationReport:
    """Summarize realized closed-trade net R outcomes, without promising an edge.

    Each R outcome must already include trading costs and slippage.
    A zero-loss sample has undefined profit factor (None), not infinity.
    The status is a screening gate, not a certification of profitability.
    """
    if min_trades < 1 or not isfinite(max_allowed_drawdown_r) or max_allowed_drawdown_r <= 0:
        raise ValueError("Invalid validation thresholds")
    trades = tuple(float(x) for x in returns_r)
    if not all(isfinite(x) for x in trades):
        raise ValueError("All net R outcomes must be finite")
    if not trades:
        return ValidationReport(0, None, None, 0.0, None, 0.0, "insufficient_data", ("No closed trades recorded",))
    wins = [x for x in trades if x > 0]
    losses = [x for x in trades if x < 0]
    gross_profit = sum(wins)
    gross_loss = -sum(losses)
    factor = gross_profit / gross_loss if gross_loss > 0 else None
    equity = peak = drawdown = 0.0
    for value in trades:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    expectancy = mean(trades)
    reasons = []
    if len(trades) < min_trades:
        reasons.append(f"Only {len(trades)} of {min_trades} required closed trades")
    if expectancy <= 0:
        reasons.append("Net expectancy is not positive")
    if drawdown > max_allowed_drawdown_r:
        reasons.append("Maximum drawdown exceeds the configured limit")
    if not losses:
        reasons.append("No losing trades observed; profit factor cannot be estimated")
    status = "screen_pass" if not reasons else ("insufficient_data" if len(trades) < min_trades else "screen_fail")
    return ValidationReport(len(trades), len(wins) / len(trades), expectancy, sum(trades), factor, drawdown, status, tuple(reasons))
