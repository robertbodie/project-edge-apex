"""Durable, broker-evidenced PAPER-only gross trading journal.

Not a brokerage ledger: records only complete long brackets matched by
paper_trade_outcomes, with immutable first-observed fills. No trade writes.
Net P&L, strategy attribution, Sharpe, R-multiples and complete history are
NOT available from this bounded source.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone, date
from fastapi import APIRouter, HTTPException

from alpaca_paper_broker import paper_orders
from paper_trade_outcomes import recent_order_claims, reconcile_recent_paper_trades

router = APIRouter(prefix="/api/paper-autopilot", tags=["paper-autopilot"])
_FIELDS = ("symbol", "broker_order_id", "entry_filled_qty",
           "exit_filled_qty", "entry_avg_price", "exit_avg_price",
           "gross_realized_pnl")
_NUMERIC = set(_FIELDS[2:])


def create_verified_journal_table(cur):
    """A separate table from the manual/hypothetical paper trade journal."""
    cur.execute("""CREATE TABLE IF NOT EXISTS paper_verified_bracket_journal (
        client_order_id TEXT PRIMARY KEY,
        symbol TEXT NOT NULL,
        broker_order_id TEXT NOT NULL,
        entry_filled_qty NUMERIC(24,8) NOT NULL CHECK(entry_filled_qty > 0),
        exit_filled_qty NUMERIC(24,8) NOT NULL CHECK(exit_filled_qty > 0),
        entry_avg_price NUMERIC(24,8) NOT NULL CHECK(entry_avg_price > 0),
        exit_avg_price NUMERIC(24,8) NOT NULL CHECK(exit_avg_price > 0),
        gross_realized_pnl NUMERIC(24,8) NOT NULL,
        first_observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        strategy_key TEXT,
        source TEXT NOT NULL DEFAULT 'ALPACA_PAPER_BRACKET'
    )""")
    cur.execute("""CREATE INDEX IF NOT EXISTS paper_verified_bracket_recent
        ON paper_verified_bracket_journal(first_observed_at DESC)""")


def _decimal(value, *, positive=False):
    if type(value) is bool or value is None:
        raise ValueError("Missing verified amount")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid verified amount") from None
    if not number.is_finite() or (positive and number <= 0):
        raise ValueError("Non-finite or non-positive verified amount")
    return number


def _verified_fields(trade):
    if not isinstance(trade, dict) or trade.get("state") != "CLOSED_GROSS_MATCHED":
        raise ValueError("Complete broker-matched trade required")
    client_id = trade.get("client_order_id")
    symbol = trade.get("symbol")
    broker_id = trade.get("broker_order_id")
    if (not isinstance(client_id, str) or not client_id.startswith("edge-paper-")
            or len(client_id) > 48 or not isinstance(symbol, str)
            or not symbol or len(symbol) > 16 or not symbol.replace(".", "").replace("-", "").isalnum()
            or not isinstance(broker_id, str) or not broker_id or len(broker_id) > 128):
        raise ValueError("Incomplete verified order identifiers")
    values = {"symbol":symbol, "broker_order_id":broker_id}
    for key in _NUMERIC:
        values[key] = _decimal(trade.get(key), positive=key != "gross_realized_pnl")
    if values["entry_filled_qty"] != values["exit_filled_qty"]:
        raise ValueError("Unmatched exit quantity")
    # Gross P&L rounded to 4 decimals by the read-only reconciliation layer.
    expected = ((values["exit_avg_price"]-values["entry_avg_price"])
                * values["entry_filled_qty"])
    if abs(expected-values["gross_realized_pnl"]) > (
            Decimal("0.0002") + values["entry_filled_qty"]*Decimal("0.000001")):
        raise ValueError("Inconsistent broker gross P&L")
    return client_id, values


def capture_verified_brackets(*, connection_factory, claims_reader=None,
                              orders_reader=paper_orders):
    """Read Alpaca, record closed fills idempotently. Never modify past fills."""
    read_claims = claims_reader or (lambda: recent_order_claims(connection_factory))
    reconciled = reconcile_recent_paper_trades(
        claims_reader=read_claims, orders_reader=orders_reader)
    complete = [r for r in reconciled["trades"]
                if r["state"] == "CLOSED_GROSS_MATCHED"]
    candidates = [_verified_fields(t) for t in complete]
    inserted = 0
    # One transaction: any inconsistent previously captured trade rolls back
    # the entire sync, rather than silently rewriting broker history.
    with connection_factory() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                for client_id, data in candidates:
                    cur.execute("""INSERT INTO paper_verified_bracket_journal
                        (client_order_id,symbol,broker_order_id,
                         entry_filled_qty,exit_filled_qty,entry_avg_price,
                         exit_avg_price,gross_realized_pnl)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (client_order_id) DO NOTHING
                        RETURNING client_order_id""",
                        (client_id, *[data[x] for x in _FIELDS]))
                    if cur.fetchone() is not None:
                        inserted += 1
                        continue
                    cur.execute("""SELECT symbol,broker_order_id,entry_filled_qty,
                        exit_filled_qty,entry_avg_price,exit_avg_price,
                        gross_realized_pnl FROM paper_verified_bracket_journal
                        WHERE client_order_id=%s""", (client_id,))
                    previous = cur.fetchone()
                    if previous is None or any(
                        _decimal(previous[key]) != data[key] if key in _NUMERIC
                        else previous[key] != data[key] for key in _FIELDS
                    ):
                        raise RuntimeError("Prior journal fill conflicts with current broker")
    return {
        "mode":"ALPACA_PAPER", "execution_enabled":False,
        "captured_new":inserted,
        "confirmed_matches_in_recent_window":len(candidates),
        "already_captured":len(candidates)-inserted,
        "needs_review":reconciled["unverified_count"],
        "complete_broker_history":False,
        "journal_not_net_pnl":True,
    }


def _decimal_json(value):
    return float(_decimal(value))


def read_verified_performance(connection_factory, *, limit=50):
    limit = max(1, min(int(limit), 100))
    with connection_factory() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT COUNT(*) AS closed_count,
                COALESCE(SUM(gross_realized_pnl),0) AS total_gross,
                COALESCE(SUM(CASE WHEN gross_realized_pnl > 0
                    THEN 1 ELSE 0 END),0) AS wins,
                COALESCE(SUM(CASE WHEN gross_realized_pnl < 0
                    THEN 1 ELSE 0 END),0) AS losses,
                COALESCE(SUM(CASE WHEN gross_realized_pnl = 0
                    THEN 1 ELSE 0 END),0) AS breakeven,
                COALESCE(SUM(CASE WHEN gross_realized_pnl > 0
                    THEN gross_realized_pnl ELSE 0 END),0) AS gross_winning_total,
                COALESCE(SUM(CASE WHEN gross_realized_pnl < 0
                    THEN gross_realized_pnl ELSE 0 END),0) AS gross_losing_total,
                MIN(first_observed_at) AS first_observed,
                MAX(first_observed_at) AS last_observed
                FROM paper_verified_bracket_journal""")
            summary = dict(cur.fetchone())
            cur.execute("""SELECT client_order_id,symbol,broker_order_id,
                entry_filled_qty,exit_filled_qty,entry_avg_price,
                exit_avg_price,gross_realized_pnl,first_observed_at,
                strategy_key,source FROM paper_verified_bracket_journal
                ORDER BY first_observed_at DESC,client_order_id DESC
                LIMIT %s""", (limit,))
            recent = [dict(row) for row in cur.fetchall()]
    count = int(summary["closed_count"])
    wins = int(summary["wins"])
    losses = int(summary["losses"])
    breakeven = int(summary["breakeven"])
    gross_total = _decimal(summary["total_gross"])
    gross_winners = _decimal(summary["gross_winning_total"])
    gross_losers = _decimal(summary["gross_losing_total"])
    result_rows = []
    for row in recent:
        for key in _NUMERIC:
            row[key] = _decimal_json(row[key])
        for key in ("first_observed_at",):
            if row.get(key) is not None:
                row[key] = row[key].isoformat() if hasattr(row[key],"isoformat") else str(row[key])
        result_rows.append(row)
    return {
        "mode":"ALPACA_PAPER", "source":"PERSISTED_BROKER_MATCHED_BRACKETS",
        "read_only":True,
        "journal_scope":"only_verified_EDGE_long_brackets_observed_since_capture_started",
        "complete_broker_history":False,
        "verified_closed_count":count,
        "gross_wins":wins,"gross_losses":losses,"gross_breakeven":breakeven,
        "total_gross_pnl":float(gross_total) if count else None,
        "average_gross_pnl":round(float(gross_total/Decimal(count)),4) if count else None,
        "descriptive_gross_win_rate_pct":round(wins*100/count,1) if count else None,
        "gross_profit_factor":(
            round(float(gross_winners/-gross_losers),3)
            if gross_losers < 0 else None),
        "first_observed_at":str(summary["first_observed"]) if summary["first_observed"] else None,
        "last_observed_at":str(summary["last_observed"]) if summary["last_observed"] else None,
        "strategy_attribution_available":False,
        "net_pnl_available":False,
        "risk_adjusted_metrics_available":False,
        "enough_trades_for_preliminary_review":count>=100,
        "assessment":(
            "No broker-matched closed paper trades captured yet. "
            "Keep collection running; do not assume zero P&L."
            if count==0 else
            "Small sample: these descriptive gross results cannot establish "
            "strategy skill, expected returns or future profitability."
            if count<100 else
            "Historical sample exceeds 100 matched paper trades, but gross "
            "fills alone cannot validate alpha. Net costs, versioned strategy "
            "attribution, out-of-sample tests and risk-adjusted metrics remain required."
        ),
        "recent_trades":result_rows,
        "performance_note":(
            "Gross PAPER bracket fill differences only; excludes fees, "
            "slippage beyond fill averages, funding, manual exits, partial "
            "trades and other account activity. Journal coverage begins "
            "when verified trades are first captured and cannot backfill "
            "orders outside the recent broker window. Win rate is descriptive "
            "only. No automated strategy promotion or live execution."
        )
    }


@router.get("/performance")
def paper_performance_report():
    from app import database_connection
    try:
        return read_verified_performance(database_connection)
    except Exception as exc:
        raise HTTPException(status_code=503,
                            detail="Paper performance journal unavailable") from exc


@router.post("/performance/sync")
def paper_performance_sync():
    """Audited data ingestion only; cannot place, cancel or edit any order."""
    from app import database_connection
    try:
        return capture_verified_brackets(connection_factory=database_connection)
    except Exception as exc:
        raise HTTPException(status_code=503,
                            detail="Paper performance sync failed; review broker fills") from exc
