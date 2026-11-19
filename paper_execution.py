"""Paper-only order execution with fail-closed broker reconciliation.

No autonomous scheduler or strategy selection. An upstream caller must supply
an already-approved proposal and a fresh broker snapshot.
"""
from dataclasses import dataclass

from alpaca_paper_broker import paper_orders, submit_paper_bracket


@dataclass(frozen=True)
class ExecutionResult:
    status: str
    client_order_id: str
    broker_order_id: str | None


def reconcile_and_submit(*, proposal, client=None, execution_enabled=False):
    """Prevent repeats using broker order history, including closed/canceled orders.

    A stable client_order_id is required per strategy signal/bar. Broker-side
    uniqueness remains the final protection against simultaneous requests.
    """
    if not execution_enabled:
        raise PermissionError("Automatic paper execution disabled")
    if not getattr(proposal, "approved", False) or not isinstance(getattr(proposal, "order", None), dict):
        raise ValueError("Approved paper proposal required")
    order = proposal.order
    key = order.get("client_order_id")
    if not isinstance(key, str) or not key.startswith("edge-paper-"):
        raise ValueError("Paper-only client order ID required")
    # Closed orders must be included to prevent resubmission after an exit.
    existing = paper_orders(client=client, status="all", limit=500)
    if any(not isinstance(row, dict) or not isinstance(row.get("client_order_id"), str) for row in existing):
        raise ValueError("Malformed broker order history; refusing submission")
    matched = next((row for row in existing if row["client_order_id"] == key), None)
    if matched is not None:
        return ExecutionResult("ALREADY_SUBMITTED", key, matched.get("id"))
    # The broker rejects reused client IDs even when outside this 500-order window.
    # Ambiguous network failures must be reconciled, never blindly retried.
    submitted = submit_paper_bracket(order, client=client)
    if not isinstance(submitted, dict) or not isinstance(submitted.get("id"), str):
        raise ValueError("Ambiguous broker response: reconcile before retry")
    return ExecutionResult("SUBMITTED_PAPER", key, submitted["id"])
