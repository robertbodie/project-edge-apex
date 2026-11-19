"""Fail-closed, deterministic eligibility gates for autonomous paper orders.

No API requests, broker calls, state mutations, or strategy selection.
"""
from dataclasses import dataclass
from math import floor, isfinite


@dataclass(frozen=True)
class PaperOrderDecision:
    approved: bool
    reasons: tuple[str, ...]
    quantity: int
    planned_risk: float
    planned_notional: float


def evaluate_paper_entry(*, symbol: str, entry: float, stop: float, target: float,
                         equity: float, buying_power: float, open_positions: int,
                         daily_realized_pnl: float, existing_symbol_exposure: bool,
                         confirmed_signal: bool, strategy_validated: bool,
                         paper_enabled: bool, market_open: bool,
                         max_positions: int = 3, risk_fraction: float = .005,
                         max_notional_fraction: float = .2,
                         daily_loss_fraction: float = .02) -> PaperOrderDecision:
    reasons = []
    values = (entry, stop, target, equity, buying_power, daily_realized_pnl,
              risk_fraction, max_notional_fraction, daily_loss_fraction)
    if not isinstance(symbol, str) or not symbol or len(symbol) > 16 or not all(c.isalnum() or c in ".-" for c in symbol):
        reasons.append("invalid_symbol")
    if any(type(x) not in (int, float) or not isfinite(x) for x in values):
        return PaperOrderDecision(False, ("non_finite_input",), 0, 0., 0.)
    if not (0 < stop < entry < target) or equity <= 0 or buying_power <= 0:
        reasons.append("invalid_prices_or_account")
    if any(type(x) not in (int, float) or x <= 0 or x > 1 for x in
           (risk_fraction, max_notional_fraction, daily_loss_fraction)):
        reasons.append("invalid_risk_configuration")
    if type(open_positions) is not int or open_positions < 0 or type(max_positions) is not int or max_positions < 1:
        reasons.append("invalid_position_count")
    elif open_positions >= max_positions:
        reasons.append("max_positions_reached")
    if existing_symbol_exposure:
        reasons.append("duplicate_symbol_exposure")
    if not confirmed_signal:
        reasons.append("signal_not_confirmed")
    if not strategy_validated:
        reasons.append("strategy_not_validated")
    if not paper_enabled:
        reasons.append("paper_execution_disabled")
    if not market_open:
        reasons.append("market_closed")
    if equity > 0 and daily_realized_pnl <= -equity * daily_loss_fraction:
        reasons.append("daily_loss_limit")
    if reasons:
        return PaperOrderDecision(False, tuple(reasons), 0, 0., 0.)
    unit_risk = entry - stop
    budget = min(equity * max_notional_fraction, buying_power)
    quantity = min(floor(equity * risk_fraction / unit_risk), floor(budget / entry))
    if quantity < 1:
        return PaperOrderDecision(False, ("insufficient_budget",), 0, 0., 0.)
    return PaperOrderDecision(True, (), quantity, round(quantity * unit_risk, 4),
                              round(quantity * entry, 4))
