"""Single safe, authenticated orchestration entry point for EDGE paper autopilot.

The endpoint is intentionally dry-run only until trustworthy realized P/L,
cash-flow verification and strategy authorization are implemented.
"""
from uuid import uuid4
from fastapi import APIRouter, HTTPException
from paper_autopilot_cycle import run_paper_cycle
from paper_autopilot_readiness import readiness_report
from paper_experimental_tick import experimental_paper_tick
from paper_decision_ledger import (
    start_decision_run, record_decision, finish_decision_run, recent_decisions
)

router=APIRouter(prefix="/api/paper-autopilot",tags=["paper-autopilot"])


@router.post("/run")
async def run_autopilot_dry_run():
    """Execute the integrated scan cycle without permission to place orders."""
    try:
        report=await run_paper_cycle(execution=False)
    except Exception as exc:
        # Avoid leaking credentials, account identifiers, and provider internals.
        raise HTTPException(status_code=503,detail="Paper autopilot scan unavailable") from exc
    return {"run_mode":"DRY_RUN","paper_orders_submitted":0,
            "execution_enabled":False,"report":report,
            "next_steps":["Verify broker cash flows and realized P/L",
                          "Approve an independently evaluated paper strategy",
                          "Configure secure scheduled paper-only execution"]}


@router.get("/readiness")
async def paper_autopilot_readiness():
    """Conservative operational checklist; no claim of verified deployment."""
    return readiness_report()


@router.post("/experimental-tick")
async def paper_experimental_tick_endpoint():
    """Opt-in paper-only experimental execution, protected by EDGE token."""
    from app import database_connection
    run_id = uuid4()
    try:
        # Failure to start a durable run prevents any broker submission.
        start_decision_run(database_connection, run_id)
        result = await experimental_paper_tick(
            connection_factory=database_connection,
            decision_recorder=lambda event: record_decision(
                database_connection, run_id, event))
        finish_decision_run(database_connection, run_id, result)
        return result
    except Exception as exc:
        # An interrupted request does not establish that no order reached Alpaca.
        # The order-claims table and broker activity remain authoritative.
        try:
            finish_decision_run(database_connection, run_id,
                                status="RECONCILIATION_REQUIRED")
        except Exception:
            pass
        raise HTTPException(status_code=503,detail="Experimental paper tick failed; reconcile broker orders") from exc


@router.get("/decisions")
def paper_decision_history():
    """Recent persisted paper decisions, without placing broker orders."""
    from app import database_connection
    try:
        return recent_decisions(database_connection)
    except Exception as exc:
        raise HTTPException(status_code=503,
                            detail="Paper decision history unavailable") from exc
