"""Durable paper-only order submission coordination.

Only accepts a previously approved proposal, with explicit execution flag.
Caller must independently refresh broker exposure, strategy evidence, and loss
limits immediately before invoking this service. No scheduler is enabled.
"""
from dataclasses import dataclass

from paper_order_claims import claim_paper_order, record_paper_order_outcome
from paper_execution import reconcile_and_submit


@dataclass(frozen=True)
class CoordinatedResult:
    status: str
    client_order_id: str
    broker_order_id: str | None


def submit_claimed_paper_order(*, connection, proposal, client=None,
                               execution_enabled=False):
    """Claim a deterministic ID durably, then reconcile and submit at most once.

    Broker/network errors after the claim become UNCERTAIN, not retryable.
    Reconciliation must be performed before resolving ambiguous attempts.
    """
    if execution_enabled is not True:
        raise PermissionError("Paper execution is disabled")
    if not getattr(proposal, "approved", False) or not isinstance(getattr(proposal, "order", None), dict):
        raise ValueError("Approved paper proposal required")
    order = proposal.order
    key = order.get("client_order_id")
    symbol = order.get("symbol")
    claim = claim_paper_order(connection, client_order_id=key, symbol=symbol)
    if not claim.claimed:
        return CoordinatedResult("DUPLICATE_CLAIM_" + claim.status, key, None)
    try:
        result = reconcile_and_submit(proposal=proposal, client=client,
                                      execution_enabled=True)
    except Exception:
        # A POST may have reached Alpaca even if the client timed out.
        record_paper_order_outcome(connection, client_order_id=key, status="UNCERTAIN")
        raise
    # Reconciliation may find an order previously placed by another process.
    record_paper_order_outcome(connection, client_order_id=key,
                               status="SUBMITTED", broker_order_id=result.broker_order_id)
    return CoordinatedResult(result.status, key, result.broker_order_id)
