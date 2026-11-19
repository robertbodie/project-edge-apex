"""Read-only Alpaca paper order activity, sourced exclusively from the broker.

A filled order is not proof of realized trade P&L. Never infer profitability
from order status, nested bracket legs, or current account equity alone.
"""
import math
from fastapi import APIRouter, HTTPException
import httpx
from alpaca_paper_broker import paper_account, paper_positions, paper_orders

router = APIRouter(prefix="/api/paper-autopilot", tags=["paper-autopilot"])


def _money(value):
    if value is None:
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _order_row(order):
    if not isinstance(order, dict):
        raise ValueError("Malformed broker order")
    fields = ("id", "client_order_id", "symbol", "side", "type",
              "order_class", "status", "qty", "filled_qty",
              "filled_avg_price", "created_at", "submitted_at",
              "filled_at", "canceled_at", "failed_at", "replaced_at")
    row = {key: order.get(key) for key in fields}
    # Alpaca supplies child protective orders under legs when nested=true.
    legs = order.get("legs") or []
    if not isinstance(legs, list):
        raise ValueError("Malformed broker bracket legs")
    row["legs"] = [{key: leg.get(key) for key in
                    ("id", "symbol", "side", "type", "status", "qty",
                     "filled_qty", "filled_avg_price", "filled_at")}
                   for leg in legs if isinstance(leg, dict)]
    row["origin"] = ("EDGE_APEX" if str(row["client_order_id"] or "").startswith("edge-paper-")
                     else "OTHER_PAPER")
    return row


def broker_activity(*, account_reader=paper_account, positions_reader=paper_positions,
                    orders_reader=paper_orders):
    account = account_reader()
    positions = positions_reader()
    orders = orders_reader(status="all", limit=100)
    if not isinstance(account, dict) or not isinstance(positions, list) or not isinstance(orders, list):
        raise ValueError("Malformed Alpaca paper response")
    rows = [_order_row(o) for o in orders]
    equity = _money(account.get("equity"))
    last_equity = _money(account.get("last_equity"))
    unrealized = [_money(p.get("unrealized_pl")) for p in positions if isinstance(p, dict)]
    return {
        "mode": "ALPACA_PAPER",
        "source": "ALPACA_BROKER",
        "read_only": True,
        "account": {
            "equity": equity,
            "last_equity": last_equity,
            "cash": _money(account.get("cash")),
            "buying_power": _money(account.get("buying_power")),
            "status": account.get("status"),
        },
        "open_position_count": len(positions),
        "open_position_unrealized_pl": sum(x for x in unrealized if x is not None)
                                      if len(unrealized) == len(positions) else None,
        "orders": rows,
        "edge_order_count": sum(o["origin"] == "EDGE_APEX" for o in rows),
        "filled_order_count": sum(_money(o.get("filled_qty")) is not None and
                                  _money(o.get("filled_qty")) > 0 for o in rows),
        "performance_note": "Open-position unrealized P/L is broker-reported. Verified realized P/L, net return, win rate and strategy attribution are not yet available. Recent orders are limited to 100.",
    }


@router.get("/activity")
def paper_autopilot_activity():
    try:
        return broker_activity()
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Alpaca paper activity unavailable") from exc
