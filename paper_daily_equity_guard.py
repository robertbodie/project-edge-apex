"""Conservative paper-account intraday equity drawdown guard.

Alpaca account.last_equity is prior-day closing equity. Equity change includes
unrealized P/L, deposits and withdrawals, so this is NOT realized trading P/L.
Fail closed if cash flows or trustworthy broker equity data are unavailable.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class DailyEquityGuard:
    permitted: bool
    reasons: tuple[str, ...]
    equity_change: float | None
    loss_limit_dollars: float | None


def _money(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("invalid broker monetary value")
    if not d.is_finite():
        raise ValueError("non-finite broker monetary value")
    return d


def evaluate_daily_equity_guard(*, account, cash_flows_verified=False,
                                net_cash_flow=0, max_daily_loss_fraction="0.02"):
    """Fail closed on missing or unverified cash-flow reconciliation.

    Positive cash flow = net deposits. Negative cash flow = net withdrawals.
    This guard does not establish realized P/L or prove strategy profitability.
    """
    if not isinstance(account, dict):
        return DailyEquityGuard(False, ("account_unavailable",), None, None)
    try:
        equity = _money(account["equity"])
        last_equity = _money(account["last_equity"])
        cash_flow = _money(net_cash_flow)
        fraction = _money(max_daily_loss_fraction)
    except (KeyError, ValueError):
        return DailyEquityGuard(False, ("invalid_equity_data",), None, None)
    if equity <= 0 or last_equity <= 0 or not Decimal("0") < fraction <= Decimal("0.1"):
        return DailyEquityGuard(False, ("invalid_equity_or_limit",), None, None)
    if cash_flows_verified is not True:
        return DailyEquityGuard(False, ("cash_flows_not_verified",), None, None)
    change = equity - last_equity - cash_flow
    limit = last_equity * fraction
    if change <= -limit:
        return DailyEquityGuard(False, ("daily_equity_loss_limit",), float(change), float(limit))
    return DailyEquityGuard(True, (), float(change), float(limit))
