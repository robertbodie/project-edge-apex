"""Deterministic, read-only candidate trade plans for EDGE Apex.

This module does NOT authorize an order or claim profitability.
A plan is always gated until a separate strategy validation and paper review.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import floor, isfinite
from typing import Mapping


@dataclass(frozen=True)
class TradePlan:
    symbol: str
    side: str
    status: str
    entry_trigger: float | None
    protective_stop: float | None
    target: float | None
    risk_per_unit: float | None
    reward_to_risk: float | None
    max_units: int | None
    max_planned_loss: float | None
    reasons: tuple[str, ...]

    def to_dict(self) -> dict:
        return asdict(self)


def build_breakout_plan(
    *,
    symbol: str,
    latest_close: float,
    resistance: float,
    atr: float,
    account_equity: float,
    risk_fraction: float = 0.005,
    target_multiple: float = 2.0,
    max_notional_fraction: float = 0.20,
    evidence_confirmed: bool = False,
    backtest_validated: bool = False,
) -> TradePlan:
    """Create a hypothetical long breakout plan from independently supplied values.

    The entry is a *trigger*, not a market order. Stop and target are hypothetical
    levels. Max planned loss excludes gaps, execution costs and slippage.
    """
    values = (latest_close, resistance, atr, account_equity, risk_fraction, target_multiple, max_notional_fraction)
    if not symbol or not symbol.replace(".", "").replace("-", "").isalnum() or not all(isfinite(v) for v in values):
        raise ValueError("Invalid trade plan inputs")
    if min(latest_close, resistance, atr, account_equity, risk_fraction, target_multiple, max_notional_fraction) <= 0:
        raise ValueError("All numeric inputs must be positive")
    if risk_fraction > 0.02 or max_notional_fraction > 1 or target_multiple < 1:
        raise ValueError("Risk parameters outside supported guardrails")
    entry = round(resistance, 4)
    stop = round(entry - 2 * atr, 4)
    if stop <= 0 or stop >= entry:
        raise ValueError("ATR produces an invalid protective stop")
    unit_risk = entry - stop
    target = round(entry + target_multiple * unit_risk, 4)
    risk_budget = account_equity * risk_fraction
    qty_by_risk = floor(risk_budget / unit_risk)
    qty_by_notional = floor(account_equity * max_notional_fraction / entry)
    units = max(0, min(qty_by_risk, qty_by_notional))
    reasons = []
    if latest_close <= resistance:
        reasons.append("Price has not closed above resistance")
    if not evidence_confirmed:
        reasons.append("Breakout evidence has not been independently confirmed")
    if not backtest_validated:
        reasons.append("Out-of-sample profitability has not been validated")
    if units == 0:
        reasons.append("Risk and notional limits do not permit one whole unit")
    reasons.append("Paper execution and broker safeguards have not been approved")
    return TradePlan(
        symbol=symbol.upper(), side="long", status="NO_TRADE",
        entry_trigger=entry, protective_stop=stop, target=target,
        risk_per_unit=round(unit_risk, 4),
        reward_to_risk=round((target - entry) / unit_risk, 3),
        max_units=units, max_planned_loss=round(units * unit_risk, 2),
        reasons=tuple(reasons),
    )
