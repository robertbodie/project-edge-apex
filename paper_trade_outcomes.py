"""Read-only reconciliation of EDGE paper order claims against Alpaca PAPER fills.

This endpoint can identify complete *gross* bracket trades only. It does not
calculate net P&L, fee-adjusted returns, strategy expectancy or live results.
When broker evidence is incomplete, results are explicitly unverified.
No broker submissions are possible from this module.
"""
from __future__ import annotations

import math
from datetime import date, datetime
from fastapi import APIRouter, HTTPException
import httpx

from alpaca_paper_broker import paper_orders

router = APIRouter(prefix="/api/paper-autopilot", tags=["paper-autopilot"])


def _positive(value, *, zero=False):
    if value is None or type(value) is bool:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(result) or (result < 0 if zero else result <= 0):
        return None
    return result


def _text(value):
    return value.isoformat() if isinstance(value, (datetime, date)) else value


def recent_order_claims(connection_factory, limit=40):
    limit = max(1, min(int(limit), 100))
    with connection_factory() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT client_order_id,symbol,status,broker_order_id,
                created_at,updated_at FROM paper_order_claims
                ORDER BY created_at DESC LIMIT %s""", (limit,))
            rows = cur.fetchall()
    return [{key: _text(value) for key, value in dict(row).items()} for row in rows]


def _fill_sums(legs, symbol):
    """Return total sell shares and their cost basis, or an ambiguity reason."""
    if not isinstance(legs, list):
        return None, None, "invalid_bracket_legs"
    filled = []
    seen_ids = set()
    for leg in legs:
        if not isinstance(leg, dict):
            return None, None, "invalid_bracket_leg"
        leg_id = leg.get("id")
        if not isinstance(leg_id, str) or not leg_id or leg_id in seen_ids:
            return None, None, "duplicate_or_missing_leg_id"
        seen_ids.add(leg_id)
        if leg.get("symbol") != symbol or leg.get("side") != "sell":
            return None, None, "unexpected_bracket_leg"
        qty = _positive(leg.get("filled_qty"), zero=True)
        if qty is None:
            return None, None, "missing_leg_filled_qty"
        if qty:
            price = _positive(leg.get("filled_avg_price"))
            if price is None:
                return None, None, "missing_exit_fill_price"
            filled.append((qty, price))
    return sum(q for q, _ in filled), sum(q * p for q, p in filled), None


def reconcile_claim(claim, orders_by_client):
    """Map one durable claim to a recent Alpaca paper bracket, never guessing."""
    client_id = claim.get("client_order_id")
    symbol = claim.get("symbol")
    row = {
        "client_order_id": client_id,
        "symbol": symbol,
        "claim_status": claim.get("status"),
        "broker_order_id": claim.get("broker_order_id"),
        "created_at": claim.get("created_at"),
        "state": "REVIEW_REQUIRED",
        "gross_realized_pnl": None,
        "entry_filled_qty": None,
        "exit_filled_qty": None,
        "entry_avg_price": None,
        "exit_avg_price": None,
        "reason": "unverified_order",
    }
    # Claim records are the source of identity, never a user-provided symbol.
    if not isinstance(client_id, str) or not client_id.startswith("edge-paper-"):
        row["reason"] = "invalid_claim_id"
        return row
    if claim.get("status") != "SUBMITTED":
        row["reason"] = "claim_" + str(claim.get("status") or "unknown").lower()
        return row
    matches = orders_by_client.get(client_id, [])
    if len(matches) != 1:
        row["reason"] = ("broker_order_not_in_recent_window" if not matches
                         else "duplicate_broker_order_match")
        return row
    order = matches[0]
    if not isinstance(order, dict) or order.get("symbol") != symbol:
        row["reason"] = "broker_symbol_mismatch"
        return row
    broker_id = claim.get("broker_order_id")
    actual_broker_id = order.get("id")
    if not isinstance(actual_broker_id, str) or not actual_broker_id:
        row["reason"] = "missing_broker_order_id"
        return row
    if broker_id and broker_id != actual_broker_id:
        row["reason"] = "broker_order_id_mismatch"
        return row
    row["broker_order_id"] = actual_broker_id
    if order.get("side") != "buy" or order.get("order_class") != "bracket":
        row["reason"] = "not_a_long_bracket"
        return row
    row["broker_status"] = order.get("status")
    entry_qty = _positive(order.get("filled_qty"), zero=True)
    expected_qty = _positive(order.get("qty"))
    if entry_qty is None or expected_qty is None or entry_qty > expected_qty:
        row["reason"] = "invalid_entry_quantity"
        return row
    row["entry_filled_qty"] = entry_qty
    if entry_qty == 0:
        row["state"] = "ENTRY_UNFILLED"
        row["reason"] = "no_entry_fill"
        return row
    entry_avg = _positive(order.get("filled_avg_price"))
    if entry_avg is None:
        row["reason"] = "missing_entry_fill_price"
        return row
    row["entry_avg_price"] = entry_avg
    if entry_qty < expected_qty or order.get("status") != "filled":
        row["state"] = "PARTIAL_OR_UNCONFIRMED_ENTRY"
        row["reason"] = "entry_not_fully_filled"
        return row
    exited_qty, exited_value, error = _fill_sums(order.get("legs"), symbol)
    if error:
        row["reason"] = error
        return row
    row["exit_filled_qty"] = exited_qty
    if exited_qty > entry_qty + 1e-8:
        row["reason"] = "exit_exceeds_entry"
        return row
    if exited_qty < entry_qty - 1e-8:
        row["state"] = "ENTRY_FILLED_EXIT_INCOMPLETE"
        row["reason"] = "exit_unfilled_or_partial"
        return row
    row["state"] = "CLOSED_GROSS_MATCHED"
    row["reason"] = "broker_bracket_quantities_matched"
    row["exit_avg_price"] = round(exited_value / exited_qty, 6)
    row["gross_realized_pnl"] = round(exited_value - entry_qty * entry_avg, 4)
    return row


def reconcile_recent_paper_trades(*, claims_reader, orders_reader=paper_orders):
    # Read the broker only; no write or broker submission on this path.
    claims = claims_reader()
    orders = orders_reader(status="all", limit=500)
    if not isinstance(claims, list) or not isinstance(orders, list):
        raise ValueError("Malformed paper trade source")
    by_client = {}
    for order in orders:
        if not isinstance(order, dict):
            raise ValueError("Malformed paper broker order")
        client_id = order.get("client_order_id")
        if isinstance(client_id, str) and client_id.startswith("edge-paper-"):
            by_client.setdefault(client_id, []).append(order)
    rows = [reconcile_claim(claim, by_client) for claim in claims]
    closed = [r for r in rows if r["state"] == "CLOSED_GROSS_MATCHED"]
    return {
        "mode": "ALPACA_PAPER",
        "read_only": True,
        "scope": "recent_edge_order_claims",
        "broker_order_window": 500,
        "claim_window": len(claims),
        "complete_account_history": False,
        "broker_match_count": len(closed),
        "unverified_count": sum(r["state"] == "REVIEW_REQUIRED" for r in rows),
        "closed_trade_count": len(closed),
        "matched_gross_pnl": round(sum(r["gross_realized_pnl"] for r in closed), 4) if closed else None,
        "matched_gross_wins": sum(r["gross_realized_pnl"] > 0 for r in closed),
        "trades": rows,
        "performance_note": (
            "Only complete quantity-matched EDGE bracket entries/exits are counted. "
            "Gross broker fill differences exclude fees, other cash flows and unmatched "
            "orders. This recent snapshot is not full account history, net P&L, "
            "validated win rate or proof of a profitable strategy."
        ),
    }


@router.get("/outcomes")
def paper_trade_outcomes():
    from app import database_connection
    try:
        return reconcile_recent_paper_trades(
            claims_reader=lambda: recent_order_claims(database_connection))
    except (httpx.HTTPError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(
            status_code=503, detail="Paper trade outcomes unavailable"
        ) from exc
    except Exception as exc:
        # Database errors must not leak connection strings or credentials.
        raise HTTPException(
            status_code=503, detail="Paper trade outcomes unavailable"
        ) from exc
