"""Opt-in experimental Alpaca paper autopilot.

This is a sandbox experiment, not a validated profitable strategy. Live
trading endpoints are never used. Defaults OFF; requires three server flags.
"""
import os
import asyncio
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from alpaca_paper_broker import paper_broker_snapshot
from paper_autopilot_controller import propose_paper_order
from paper_submission_service import submit_claimed_paper_order
from paper_watchlist_scan import scan_watchlist
from paper_fresh_entry import fresh_entry
from paper_context_policy import retrieve_context


def enabled():
    return all(os.getenv(key,"").strip().lower()=="true" for key in (
        "EDGE_PAPER_AUTOPILOT_ENABLED",
        "EDGE_PAPER_EXECUTION_ENABLED",
        "EDGE_EXPERIMENTAL_STRATEGY_AUTHORIZED"))


async def experimental_paper_tick(*, connection_factory, scanner=None,
                                  snapshot_reader=None, submitter=None,
                                  now=None, context_retriever=None, decision_recorder=None):
    """Submit small paper-only breakout brackets during regular US session.

    Uses the broker's last_equity and current equity as a conservative
    drawdown cap; deliberately blocks on transfers/uncertain account changes
    via the operator's no-transfers sandbox declaration. Realized P/L is NOT
    inferred from equity movement. Paper experimental gate uses a conservative
    lower-bound daily P/L proxy only for loss blocking, not reporting.
    """
    if not enabled():
        return {"status":"DISABLED","orders":[]}
    if os.getenv("EDGE_PAPER_NO_TRANSFERS","").lower()!="true":
        return {"status":"BLOCKED_NO_TRANSFER_ATTESTATION","orders":[]}
    now=now or datetime.now(timezone.utc)
    local=now.astimezone(ZoneInfo("America/New_York"))
    if local.weekday()>4 or not (local.hour>=10 and (local.hour<15 or (local.hour==15 and local.minute<=30))):
        return {"status":"OUTSIDE_ENTRY_WINDOW","orders":[]}
    reader=snapshot_reader or paper_broker_snapshot
    snapshot=reader()
    if not isinstance(snapshot,dict) or snapshot.get("mode")!="ALPACA_PAPER":
        return {"status":"INVALID_BROKER_SNAPSHOT","orders":[]}
    account=snapshot.get("account")
    if not isinstance(account,dict) or account.get("status")!="ACTIVE" or account.get("trading_blocked") is not False:
        return {"status":"ACCOUNT_BLOCKED","orders":[]}
    try:
        equity=float(account["equity"]); previous=float(account["last_equity"])
        if not (0<equity and 0<previous and equity>previous*.98):
            return {"status":"EQUITY_DRAWDOWN_GUARD","orders":[]}
    except (ValueError,TypeError,KeyError):
        return {"status":"EQUITY_UNAVAILABLE","orders":[]}
    if not isinstance(snapshot.get("clock"),dict) or snapshot["clock"].get("is_open") is not True:
        return {"status":"MARKET_CLOSED","orders":[]}
    scan=await (scanner or scan_watchlist)()
    candidates=scan.get("candidates",[])
    if not isinstance(candidates,list):
        return {"status":"SCAN_UNAVAILABLE","orders":[]}
    results=[]
    def emit(decision, *, visible=True):
        # Persist the decision before moving on. A storage error stops the tick
        # rather than silently executing without an audit trail.
        if decision_recorder is not None:
            decision_recorder(decision)
        if visible:
            results.append(decision)
    # Rank technical breakout candidates using bounded, source-attributed public
    # evidence before requesting fresh execution prices. This is a paper-only
    # experimental filter, not a profitable-strategy claim.
    confirmed=[c for c in candidates if isinstance(c,dict) and c.get("confirmed") is True]
    context_reader=context_retriever or retrieve_context
    async def contextualize(signal):
        try:
            result=await context_reader(signal["symbol"],now=now)
            if not isinstance(result,dict) or result.get("symbol")!=signal["symbol"] or type(result.get("eligible")) is not bool:
                raise ValueError("Invalid context result")
            return signal,result
        except Exception:
            return signal,{"symbol":signal.get("symbol"),"eligible":False,
                           "ranking_points":0,
                           "block_reasons":["public_context_unavailable"],
                           "source_status":{}}
    # The position cap is three; bound expensive SEC/news requests and
    # report all candidates skipped due to this collection limit.
    selected=confirmed[:3]
    other=confirmed[3:]
    assessed=await asyncio.gather(*(contextualize(x) for x in selected))
    assessed.sort(key=lambda pair:(-pair[1].get("ranking_points",0),pair[0].get("symbol","")))
    for signal in other:
        emit({"symbol":signal.get("symbol"),"status":"NOT_EVALUATED_CONTEXT_CAP",
                        "reasons":["max_three_context_candidates_per_tick"]})
    for signal,context in assessed:
        symbol=signal.get("symbol")
        if context.get("eligible") is not True:
            emit({"symbol":signal.get("symbol"),"status":"BLOCKED_CONTEXT",
                            "reasons":context.get("block_reasons",[]),
                            "context":context})
            continue
        signal=fresh_entry(signal,now=now)
        if signal is None:
            emit({"symbol":symbol,"status":"BLOCKED_STALE_OR_UNAVAILABLE_QUOTE","context":context})
            continue
        fresh=reader()
        fresh_account=fresh.get("account")
        if not isinstance(fresh_account,dict) or fresh_account.get("status")!="ACTIVE" or fresh_account.get("trading_blocked") is not False or fresh.get("clock",{}).get("is_open") is not True:
            emit({"symbol":symbol,"status":"BLOCKED_BROKER_RECHECK",
                  "reasons":["broker_or_market_unavailable"],"context":context})
            break
        try:
            current=float(fresh_account["equity"])
            prior=float(fresh_account["last_equity"])
            if not (current>0 and prior>0 and current>prior*.98):
                emit({"symbol":symbol,"status":"BLOCKED_BROKER_RECHECK",
                      "reasons":["equity_loss_guard"],"context":context})
                break
        except (KeyError,TypeError,ValueError):
            emit({"symbol":symbol,"status":"BLOCKED_BROKER_RECHECK",
                  "reasons":["equity_unavailable"],"context":context})
            break
        # Explicit experimental authorization, NOT a claim of validation.
        # The existing sizing controller uses strategy_validated as its
        # eligibility bit; only opt-in paper experiments can reach this path.
        proposal=propose_paper_order(signal=signal,snapshot=fresh,
            paper_enabled=True,strategy_validated=True,
            daily_realized_pnl=min(0.0,current-prior),
            session_key=str(signal["signal_bar"])+":experimental-paper-v1")
        if not proposal.approved:
            emit({"symbol":signal.get("symbol"),"status":"BLOCKED","reasons":proposal.reasons,"context":context})
            continue
        # Recorded *before* broker submission. The existing atomic claim
        # remains the authority for deduplicating an uncertain broker POST.
        emit({"symbol":symbol,"status":"APPROVED_FOR_PAPER_SUBMISSION",
              "reasons":[],"context":context},visible=False)
        with connection_factory() as connection:
            outcome=(submitter or submit_claimed_paper_order)(
                connection=connection,proposal=proposal,execution_enabled=True)
        emit({"symbol":signal["symbol"],"status":outcome.status,
                        "broker_order_id":outcome.broker_order_id,"context":context})
    return {"status":"EXPERIMENTAL_PAPER","orders":results,
            "scanned_count":len(candidates),
            "confirmed_count":sum(isinstance(x,dict) and x.get("confirmed") is True for x in candidates),
            "strategy_validated":False,"paper_only":True}
