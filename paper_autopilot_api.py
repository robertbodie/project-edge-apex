"""Single safe, authenticated orchestration entry point for EDGE paper autopilot.

The endpoint is intentionally dry-run only until trustworthy realized P/L,
cash-flow verification and strategy authorization are implemented.
"""
from fastapi import APIRouter, HTTPException
from paper_autopilot_cycle import run_paper_cycle
from paper_autopilot_readiness import readiness_report
from paper_experimental_tick import experimental_paper_tick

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
    try:
        return await experimental_paper_tick(connection_factory=database_connection)
    except Exception as exc:
        raise HTTPException(status_code=503,detail="Experimental paper tick failed; reconcile broker orders") from exc
