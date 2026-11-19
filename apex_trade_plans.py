"""Read-only, evidence-backed paper trade plan previews for Apex AI.

This endpoint NEVER submits broker orders. Planned levels are from a confirmed
daily signal and, if available, a recent Alpaca IEX trade reference. A passing
preview is not an actual approval, a validated strategy, or a broker fill.
"""
import asyncio
import math
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException

from alpaca_paper_broker import paper_broker_snapshot
from paper_fresh_entry import fresh_entry
from paper_order_gates import evaluate_paper_entry
from paper_watchlist_scan import scan_watchlist
from paper_experimental_tick import enabled

router = APIRouter(prefix="/api/apex", tags=["apex-plans"])


def _finite_positive(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _entry_window(now):
    local = now.astimezone(ZoneInfo("America/New_York"))
    return local.weekday() < 5 and (10 <= local.hour < 15 or (local.hour == 15 and local.minute <= 30))


def _evaluate_confirmed(signal, fresh, snapshot, *, now, engine_enabled, no_transfers):
    reasons = []
    row = {
        "symbol": signal["symbol"],
        "signal_bar": signal.get("signal_bar"),
        "signal_status": signal.get("status"),
        "confirmed_daily_breakout": True,
        "reference": "PRIOR_CLOSED_DAILY_BAR",
        "signal_entry": _finite_positive(signal.get("entry")),
        "signal_stop": _finite_positive(signal.get("stop")),
        "signal_target": _finite_positive(signal.get("target")),
        "proposed_entry": None, "proposed_stop": None, "proposed_target": None,
        "estimated_quantity": None, "estimated_risk_usd": None,
        "decision": "BLOCKED", "reasons": [],
    }
    if not engine_enabled:
        reasons.append("experimental_paper_execution_disabled")
    if not no_transfers:
        reasons.append("no_transfer_declaration_missing")
    if not _entry_window(now):
        reasons.append("outside_paper_entry_window")
    if fresh is None:
        reasons.append("fresh_iex_reference_unavailable_or_stale")
    else:
        row.update({
            "reference": "FRESH_IEX_TRADE_INDICATIVE",
            "proposed_entry": _finite_positive(fresh.get("entry")),
            "proposed_stop": _finite_positive(fresh.get("stop")),
            "proposed_target": _finite_positive(fresh.get("target")),
            "reference_trade_time": fresh.get("reference_trade_time"),
        })
    if not isinstance(snapshot, dict) or snapshot.get("mode") != "ALPACA_PAPER":
        reasons.append("broker_snapshot_unavailable")
    elif not isinstance(snapshot.get("account"), dict):
        reasons.append("broker_account_unavailable")
    elif snapshot["account"].get("status") != "ACTIVE" or snapshot["account"].get("trading_blocked") is not False:
        reasons.append("paper_account_blocked")
    elif not isinstance(snapshot.get("clock"), dict) or snapshot["clock"].get("is_open") is not True:
        reasons.append("paper_market_closed")
    else:
        account = snapshot["account"]
        equity = _finite_positive(account.get("equity"))
        prior = _finite_positive(account.get("last_equity"))
        power = _finite_positive(account.get("buying_power"))
        positions = snapshot.get("positions")
        orders = snapshot.get("open_orders")
        if equity is None or prior is None or power is None:
            reasons.append("broker_risk_values_unavailable")
        elif not isinstance(positions, list) or not isinstance(orders, list):
            reasons.append("broker_exposure_unavailable")
        elif any(not isinstance(x, dict) or not isinstance(x.get("symbol"), str) for x in positions + orders):
            reasons.append("broker_exposure_malformed")
        elif equity <= prior * .98:
            reasons.append("daily_equity_drawdown_limit")
        elif fresh is not None and all(row.get(k) is not None for k in ("proposed_entry", "proposed_stop", "proposed_target")):
            decision = evaluate_paper_entry(
                symbol=signal["symbol"], entry=row["proposed_entry"],
                stop=row["proposed_stop"], target=row["proposed_target"],
                equity=equity, buying_power=power,
                open_positions=len(positions) + len(orders),
                daily_realized_pnl=min(0.0, equity - prior),
                existing_symbol_exposure=any(
                    x["symbol"].upper() == signal["symbol"].upper() for x in positions + orders
                ), confirmed_signal=True,
                # This flag represents the existing experimental paper-only
                # bypass, NOT an independently validated profitable strategy.
                strategy_validated=True, paper_enabled=True,
                market_open=True,
            )
            reasons.extend(decision.reasons)
            if decision.approved:
                row["estimated_quantity"] = decision.quantity
                row["estimated_risk_usd"] = decision.planned_risk
                row["estimated_notional_usd"] = decision.planned_notional
    row["reasons"] = list(dict.fromkeys(reasons))
    if not reasons:
        row["decision"] = "PASSES_INDICATIVE_PREVIEW"
    return row


async def build_trade_plans(*, scanner=None, snapshot_reader=None, quote_reader=None, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("Timezone-aware timestamp required")
    scanner = scanner or scan_watchlist
    data = await scanner(now=now)
    rows = data.get("candidates") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Scan returned invalid candidates")
    confirmed = [x for x in rows if isinstance(x, dict) and x.get("confirmed") is True]
    snapshot = None
    if confirmed:
        try:
            snapshot = await asyncio.to_thread(snapshot_reader or paper_broker_snapshot)
        except Exception:
            snapshot = None
    quote_reader = quote_reader or fresh_entry
    engine_enabled = enabled()
    no_transfers = os.getenv("EDGE_PAPER_NO_TRANSFERS", "").strip().lower() == "true"
    plans = []
    for signal in confirmed[:20]:
        if not isinstance(signal.get("symbol"), str) or not signal["symbol"]:
            continue
        try:
            quote = await asyncio.to_thread(quote_reader, signal, now=now)
        except Exception:
            quote = None
        plans.append(_evaluate_confirmed(
            signal, quote, snapshot, now=now,
            engine_enabled=engine_enabled, no_transfers=no_transfers,
        ))
    return {
        "mode": "READ_ONLY_PAPER_PLAN_PREVIEW",
        "paper_only": True, "orders_submitted": 0,
        "strategy_validated": False,
        "scan_at": data.get("scan_time") or now.isoformat(),
        "scanned_count": len(rows),
        "confirmed_count": len(confirmed),
        "plans": plans,
        "watchlist_results": [
            {"symbol": x.get("symbol"), "status": x.get("status"),
             "confirmed": x.get("confirmed") is True}
            for x in rows if isinstance(x, dict)
        ],
        "note": "Prices are indicative, not guaranteed fills. The latest IEX trade is not the NBBO ask. A preview is neither a risk approval nor an order. Actual execution rechecks all gates; daily equity comparison is not verified realized P&L.",
    }


@router.get("/trade-plans")
async def get_trade_plans():
    try:
        return await build_trade_plans()
    except Exception as exc:
        raise HTTPException(503, "Apex paper plan research unavailable") from exc
