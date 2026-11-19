"""Integrated fail-closed paper autopilot cycle.

Production default: research only. Execution requires trusted, independently
verified risk inputs and an explicit operator enablement, never HTTP flags.
"""
import os

from alpaca_paper_broker import paper_broker_snapshot
from paper_daily_equity_guard import evaluate_daily_equity_guard
from paper_autopilot_controller import propose_paper_order
from paper_submission_service import submit_claimed_paper_order
from paper_watchlist_scan import scan_watchlist


def execution_configured():
    return os.getenv("EDGE_PAPER_AUTOPILOT_ENABLED","").lower()=="true"


async def run_paper_cycle(*, connection_factory=None, snapshot_reader=None,
                          scanner=None, cash_flow_verification=None,
                          strategy_approval=None, execution=False):
    """One watchlist scan with independent broker and safety checks.

    cash_flow_verification and strategy_approval must be trusted server-side
    providers. Until implemented and wired, all proposals remain blocked.
    """
    scan = await (scanner or scan_watchlist)()
    result={"mode":"ALPACA_PAPER","scan":scan,"execution_enabled":False,
            "orders":[],"blocked_reasons":[]}
    if not execution or not execution_configured():
        result["blocked_reasons"].append("execution_disabled")
        return result
    if not callable(cash_flow_verification) or not callable(strategy_approval) or not callable(connection_factory):
        result["blocked_reasons"].append("trusted_risk_or_strategy_provider_missing")
        return result
    broker=(snapshot_reader or paper_broker_snapshot)()
    account=broker.get("account")
    if not isinstance(account,dict) or account.get("status")!="ACTIVE" or account.get("trading_blocked") is not False:
        result["blocked_reasons"].append("broker_account_not_eligible")
        return result
    cash_flows=cash_flow_verification()
    if not isinstance(cash_flows,dict) or cash_flows.get("verified") is not True:
        result["blocked_reasons"].append("cash_flows_unverified")
        return result
    guard=evaluate_daily_equity_guard(account=account,cash_flows_verified=True,
                                      net_cash_flow=cash_flows.get("net_cash_flow"))
    if not guard.permitted:
        result["blocked_reasons"].extend(guard.reasons)
        return result
    # Daily realized P/L is separate from equity movement. Never substitute
    # equity change for realized P/L in the per-trade risk gate.
    pnl=cash_flows.get("daily_realized_pnl")
    if pnl is None or cash_flows.get("realized_pnl_verified") is not True:
        result["blocked_reasons"].append("daily_realized_pnl_unverified")
        return result
    for signal in scan.get("candidates",[]):
        if signal.get("confirmed") is not True:
            continue
        if strategy_approval(signal) is not True:
            result["orders"].append({"symbol":signal.get("symbol"),"status":"STRATEGY_NOT_APPROVED"})
            continue
        # Re-fetch broker state before EACH candidate, to account for
        # submissions earlier in this cycle and external orders.
        current=(snapshot_reader or paper_broker_snapshot)()
        fresh_account=current.get("account")
        if (not isinstance(fresh_account,dict)
                or fresh_account.get("status")!="ACTIVE"
                or fresh_account.get("trading_blocked") is not False):
            result["blocked_reasons"].append("broker_trading_blocked")
            break
        # Re-verify account cash flows and realized P/L for every order.
        # A single verified snapshot at cycle start is not sufficient if an
        # earlier order, fill, deposit or withdrawal changes account risk.
        fresh_flows=cash_flow_verification()
        if not isinstance(fresh_flows,dict) or fresh_flows.get("verified") is not True:
            result["blocked_reasons"].append("cash_flows_unverified")
            break
        fresh_guard=evaluate_daily_equity_guard(
            account=fresh_account,cash_flows_verified=True,
            net_cash_flow=fresh_flows.get("net_cash_flow"))
        if not fresh_guard.permitted:
            result["blocked_reasons"].extend(fresh_guard.reasons)
            break
        if fresh_flows.get("realized_pnl_verified") is not True or fresh_flows.get("daily_realized_pnl") is None:
            result["blocked_reasons"].append("daily_realized_pnl_unverified")
            break
        proposal=propose_paper_order(
            signal=signal,snapshot=current,paper_enabled=True,
            strategy_validated=True,daily_realized_pnl=fresh_flows["daily_realized_pnl"],
            session_key=signal["signal_bar"]+":daily-breakout-v1")
        if not proposal.approved:
            result["orders"].append({"symbol":signal["symbol"],"status":"BLOCKED",
                                     "reasons":list(proposal.reasons)})
            continue
        with connection_factory() as connection:
            outcome=submit_claimed_paper_order(connection=connection,proposal=proposal,
                                                execution_enabled=True)
        result["orders"].append({"symbol":signal["symbol"],"status":outcome.status,
                                 "broker_order_id":outcome.broker_order_id})
    result["execution_enabled"]=True
    return result
