"""Autonomous paper-only decision controller.

Converts a validated signal and authoritative paper-broker snapshot into a
proposed bracket order. This module does not submit orders or schedule scans.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from math import isfinite

from alpaca_paper_broker import paper_bracket_payload
from paper_order_gates import evaluate_paper_entry


@dataclass(frozen=True)
class PaperProposal:
    approved: bool
    reasons: tuple[str, ...]
    order: dict | None


def _amount(value):
    try:
        number = float(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        raise ValueError("Invalid broker monetary value")
    if not isfinite(number):
        raise ValueError("Non-finite broker monetary value")
    return number


def propose_paper_order(*, signal: dict, snapshot: dict, paper_enabled=False,
                        strategy_validated=False, daily_realized_pnl=None,
                        session_key=None) -> PaperProposal:
    """Fail closed on missing account, order, clock, or signal evidence.

    session_key is a trusted, strategy-scoped unique bar identifier, not a
    timestamp generated per attempt. Broker order state must still be checked
    again immediately before eventual submission.
    """
    if not paper_enabled or not strategy_validated:
        return PaperProposal(False, ("paper_execution_disabled_or_unvalidated",), None)
    if daily_realized_pnl is None:
        return PaperProposal(False, ("daily_realized_pnl_unavailable",), None)
    if not isinstance(snapshot, dict) or snapshot.get("mode") != "ALPACA_PAPER":
        return PaperProposal(False, ("paper_snapshot_unavailable",), None)
    account, positions, orders, clock = (snapshot.get(k) for k in
                                          ("account", "positions", "open_orders", "clock"))
    if not isinstance(account, dict) or not isinstance(positions, list) or not isinstance(orders, list) or not isinstance(clock, dict) or type(clock.get("is_open")) is not bool:
        return PaperProposal(False, ("incomplete_broker_snapshot",), None)
    if not isinstance(signal, dict) or not isinstance(session_key, str) or not session_key or len(session_key) > 100:
        return PaperProposal(False, ("invalid_signal_identity",), None)
    try:
        symbol = signal["symbol"].upper()
        entry = _amount(signal["entry"])
        stop = _amount(signal["stop"])
        target = _amount(signal["target"])
        equity = _amount(account["equity"])
        buying_power = _amount(account["buying_power"])
        pnl = _amount(daily_realized_pnl)
    except (KeyError, AttributeError, ValueError):
        return PaperProposal(False, ("invalid_account_or_signal_data",), None)
    if not isinstance(symbol, str) or not symbol or len(symbol)>16 or not all(c.isalnum() or c in ".-" for c in symbol):
        return PaperProposal(False, ("invalid_symbol",), None)
    if any(not isinstance(row, dict) or not isinstance(row.get("symbol"), str) for row in positions + orders):
        return PaperProposal(False, ("malformed_broker_exposure",), None)
    # Pending order exposure counts even before a fill.
    exposure = any(row["symbol"].upper() == symbol for row in positions + orders)
    decision = evaluate_paper_entry(
        symbol=symbol, entry=entry, stop=stop, target=target, equity=equity,
        buying_power=buying_power, open_positions=len(positions)+len(orders),
        daily_realized_pnl=pnl, existing_symbol_exposure=exposure,
        confirmed_signal=signal.get("confirmed") is True,
        strategy_validated=strategy_validated, paper_enabled=paper_enabled,
        market_open=clock["is_open"])
    if not decision.approved:
        return PaperProposal(False, decision.reasons, None)
    unique = sha256((symbol+"|"+session_key).encode()).hexdigest()[:28]
    order = paper_bracket_payload(
        symbol=symbol, quantity=decision.quantity, entry_limit=entry,
        stop_price=stop, target_price=target,
        client_order_id="edge-paper-"+unique)
    return PaperProposal(True, (), order)
