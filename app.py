"""EDGE Apex v0.7B: paper-only read-only monitoring and market registry."""
import os
import logging
import secrets
import datetime as dt
import json
from pathlib import Path
from typing import Optional
from paper_trade_evaluation import PaperFill, evaluate_paper_fills
from alpaca_paper_broker import paper_broker_snapshot
from paper_order_claims import create_claim_table
from paper_decision_ledger import create_decision_tables
from paper_performance import create_verified_journal_table
from paper_position_lifecycle import open_paper_position, close_paper_position, paper_position_summary, PaperPosition

import httpx
import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, HTTPException, Header, Depends, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from market_data import router as market_data_router
from paper_watchlist_scan import router as paper_watchlist_scan_router
from paper_autopilot_api import router as paper_autopilot_api_router
from paper_broker_activity import router as paper_broker_activity_router
from paper_performance import router as paper_performance_router
from paper_trade_outcomes import router as paper_trade_outcomes_router
from crypto_market import router as crypto_market_router
from crypto_technical import router as crypto_technical_router
from crypto_research import router as crypto_research_router
from crypto_validation import router as crypto_validation_router
from crypto_analyst import router as crypto_analyst_router
from apex_ai import router as apex_ai_router
from apex_intelligence_brief import router as apex_intelligence_brief_router
from apex_trade_plans import router as apex_trade_plans_router
from sentinel_history import router as sentinel_history_router, initialize as initialize_sentinel
from sentinel_filings import router as sentinel_filings_router
from sentinel_stocks import router as sentinel_stocks_router, initialize as initialize_sentinel_stocks
from sentinel_recovery import router as sentinel_recovery_router, initialize as initialize_sentinel_recovery
from batch_scanner import router as batch_scanner_router
from opportunity_radar import router as opportunity_radar_router
from historical_backtest import router as historical_backtest_router
from breakout_intelligence import router as breakout_intelligence_router
from breakout_radar import router as breakout_radar_router
from dynamic_breakout_discovery import router as dynamic_breakout_discovery_router
from liquidity_first_discovery import router as liquidity_first_discovery_router
from breakout_stage_backtest import router as breakout_stage_backtest_router
from multi_breakout_stage_backtest import router as multi_breakout_stage_backtest_router
from retest_validation import router as retest_validation_router
from retest_data_quality import router as retest_data_quality_router
from multi_strategy_research import router as multi_strategy_research_router
from hybrid_strategy import router as hybrid_strategy_router
from company_research import router as company_research_router
from historical_research import router as historical_research_router
from valuation_research import router as valuation_research_router
from research_intelligence import router as research_intelligence_router
from research_narratives import router as research_narratives_router
VERSION = "1.5.5"
PAPER_URL = "https://paper-api.alpaca.markets"
BASE_DIR = Path(__file__).resolve().parent
RISK_PER_TRADE = 0.005
MAX_POSITIONS = 3
DAILY_LOSS_LIMIT = 0.02
MAX_HOLD_DAYS = 5
ATR_STOP_MULTIPLIER = 2.0
TRADING_ENABLED = False
AUTOPILOT_ENABLED = False
ENTRIES_PAUSED = True
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("edge-apex")
app = FastAPI(title="EDGE Apex Paper Only", version=VERSION)


def token_check(x_edge_token: Optional[str] = Header(None)):
    expected = os.getenv("EDGE_APPROVAL_TOKEN", "")
    if not expected:
        raise HTTPException(503, "EDGE approval token not configured")
    if not x_edge_token or not secrets.compare_digest(expected, x_edge_token):
        raise HTTPException(401, "Valid EDGE approval token required")
    return True

app.include_router(sentinel_history_router, dependencies=[Depends(token_check)])
app.include_router(paper_watchlist_scan_router, dependencies=[Depends(token_check)])
app.include_router(paper_autopilot_api_router, dependencies=[Depends(token_check)])
app.include_router(paper_broker_activity_router, dependencies=[Depends(token_check)])
app.include_router(paper_performance_router, dependencies=[Depends(token_check)])
app.include_router(paper_trade_outcomes_router, dependencies=[Depends(token_check)])
app.include_router(sentinel_filings_router, dependencies=[Depends(token_check)])
app.include_router(sentinel_stocks_router, dependencies=[Depends(token_check)])
app.include_router(sentinel_recovery_router, dependencies=[Depends(token_check)])
app.include_router(crypto_market_router, dependencies=[Depends(token_check)])
app.include_router(crypto_technical_router, dependencies=[Depends(token_check)])
app.include_router(crypto_research_router, dependencies=[Depends(token_check)])
app.include_router(crypto_validation_router, dependencies=[Depends(token_check)])
app.include_router(crypto_analyst_router, dependencies=[Depends(token_check)])
app.include_router(apex_ai_router, dependencies=[Depends(token_check)])
app.include_router(apex_intelligence_brief_router, dependencies=[Depends(token_check)])
app.include_router(apex_trade_plans_router, dependencies=[Depends(token_check)])
app.include_router(
    market_data_router,
    dependencies=[Depends(token_check)]
)
app.include_router(
    batch_scanner_router,
    dependencies=[Depends(token_check)]
)
app.include_router(
    hybrid_strategy_router,
    dependencies=[Depends(token_check)]
)
app.include_router(
    company_research_router,
    dependencies=[Depends(token_check)]
)
app.include_router(
    research_intelligence_router,
    dependencies=[Depends(token_check)]
)
app.include_router(
    research_narratives_router,
    dependencies=[Depends(token_check)]
)
app.include_router(valuation_research_router, dependencies=[Depends(token_check)])
app.include_router(historical_research_router, dependencies=[Depends(token_check)])
app.include_router(opportunity_radar_router, dependencies=[Depends(token_check)])
app.include_router(historical_backtest_router, dependencies=[Depends(token_check)])
app.include_router(breakout_intelligence_router, dependencies=[Depends(token_check)])
app.include_router(breakout_radar_router, dependencies=[Depends(token_check)])
app.include_router(dynamic_breakout_discovery_router, dependencies=[Depends(token_check)])
app.include_router(liquidity_first_discovery_router, dependencies=[Depends(token_check)])
app.include_router(breakout_stage_backtest_router, dependencies=[Depends(token_check)])
app.include_router(multi_breakout_stage_backtest_router, dependencies=[Depends(token_check)])
app.include_router(retest_validation_router, dependencies=[Depends(token_check)])
app.include_router(retest_data_quality_router, dependencies=[Depends(token_check)])
app.include_router(multi_strategy_research_router, dependencies=[Depends(token_check)])
def database_connection():
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not configured")
    if not (url.startswith("postgresql://") or url.startswith("postgres://")):
        raise RuntimeError("DATABASE_URL must be PostgreSQL")
    return psycopg.connect(url, sslmode="require", connect_timeout=10,
                           row_factory=dict_row, autocommit=True)
    

def initialize_database():
    # Existing v0.5 tables are maintained. v0.7 tables are migrated in Supabase.
    with database_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS trades (
                id TEXT PRIMARY KEY, symbol TEXT NOT NULL, qty INTEGER NOT NULL,
                entry_ref DOUBLE PRECISION NOT NULL,
                initial_stop DOUBLE PRECISION NOT NULL,
                stop DOUBLE PRECISION NOT NULL, atr DOUBLE PRECISION NOT NULL,
                entry_order_id TEXT, stop_order_id TEXT, opened_at TEXT NOT NULL,
                status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
                peak DOUBLE PRECISION NOT NULL,
                last_price DOUBLE PRECISION NOT NULL)""")
            create_claim_table(cur)
            create_decision_tables(cur)
            create_verified_journal_table(cur)
            cur.execute("""CREATE TABLE IF NOT EXISTS paper_open_positions (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                closed_at TIMESTAMPTZ,
                symbol TEXT NOT NULL, quantity INTEGER NOT NULL,
                entry_price DOUBLE PRECISION NOT NULL,
                initial_stop DOUBLE PRECISION NOT NULL,
                current_stop DOUBLE PRECISION NOT NULL,
                target DOUBLE PRECISION NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                exit_price DOUBLE PRECISION,
                exit_reason TEXT,
                CHECK (status IN ('OPEN','CLOSED'))
            )""")
            cur.execute("""CREATE TABLE IF NOT EXISTS paper_trade_journal (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                symbol TEXT NOT NULL, entry_price DOUBLE PRECISION NOT NULL,
                exit_price DOUBLE PRECISION NOT NULL, quantity INTEGER NOT NULL,
                initial_stop DOUBLE PRECISION NOT NULL,
                entry_cost DOUBLE PRECISION NOT NULL DEFAULT 0,
                exit_cost DOUBLE PRECISION NOT NULL DEFAULT 0
            )""")
            cur.execute("""CREATE TABLE IF NOT EXISTS events (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                at TEXT NOT NULL, trade_id TEXT, kind TEXT NOT NULL,
                detail TEXT NOT NULL)""")
            for table in ("edge_instruments", "edge_market_bars", "edge_scan_runs",
                          "edge_signals", "edge_reconciliation_runs", "edge_risk_alerts"):
                cur.execute("SELECT to_regclass(%s) AS table_name", ("public." + table,))
                if cur.fetchone()["table_name"] is None:
                    raise RuntimeError("Required v0.7 migration missing: " + table)
    initialize_sentinel()
    initialize_sentinel_stocks()
    initialize_sentinel_recovery()
    log.info("EDGE Apex PostgreSQL schema verified")


def database_health():
    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS result")
                return cur.fetchone()["result"] == 1
    except Exception:
        log.exception("Database health check failed")
        return False


def read_history():
    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM trades ORDER BY opened_at DESC LIMIT 30")
                trades = cur.fetchall()
                cur.execute("SELECT * FROM events ORDER BY id DESC LIMIT 30")
                events = cur.fetchall()
                return trades, events
    except Exception:
        log.exception("History retrieval failed")
        raise HTTPException(503, "Database history unavailable")


def active_local_trades():
    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM trades WHERE status NOT IN ('CLOSED','REJECTED')")
                return cur.fetchall()
    except Exception:
        log.exception("Trade retrieval failed")
        raise HTTPException(503, "Trade records unavailable")


def alpaca_headers():
    key = os.getenv("APCA_API_KEY_ID")
    secret = os.getenv("APCA_API_SECRET_KEY")
    if not key or not secret:
        raise HTTPException(503, "Alpaca paper credentials missing")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret,
            "Accept": "application/json"}


async def alpaca_get(path):
    if not path.startswith("/v2/"):
        raise HTTPException(400, "Invalid broker API path")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(PAPER_URL + path, headers=alpaca_headers())
    except httpx.RequestError:
        log.exception("Broker request failed")
        raise HTTPException(503, "Alpaca paper connection unavailable")
    if response.status_code >= 400:
        log.warning("Broker HTTP status: %s", response.status_code)
        raise HTTPException(502, f"Alpaca paper API returned HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError:
        raise HTTPException(502, "Invalid Alpaca response")


@app.on_event("startup")
def startup():
    initialize_database()
    log.info("EDGE Apex %s started in read-only paper mode", VERSION)


@app.get("/", include_in_schema=False)
def home():
    file = BASE_DIR / "static" / "index.html"
    if not file.is_file():
        raise HTTPException(503, "Dashboard HTML missing")
    # iOS installed PWAs must not silently pin yesterday's app shell.
    # Offline fallback remains inside the versioned service worker.
    return FileResponse(file, media_type="text/html",
                        headers={"Cache-Control": "no-store, max-age=0",
                                 "Pragma": "no-cache"})


# Add these imports near the top of app.py:
# from fastapi.responses import FileResponse  # already imported in v1.5.5
# from pathlib import Path                  # already imported in v1.5.5

@app.get('/manifest.webmanifest', include_in_schema=False)
def pwa_manifest():
    return FileResponse(BASE_DIR / 'static' / 'manifest.webmanifest', media_type='application/manifest+json')

@app.get('/icon.svg', include_in_schema=False)
def pwa_icon():
    return FileResponse(BASE_DIR / 'static' / 'icon.svg', media_type='image/svg+xml')

@app.get('/sw.js', include_in_schema=False)
def pwa_service_worker():
    return FileResponse(BASE_DIR / 'static' / 'sw.js',
                        media_type='text/javascript',
                        headers={'Service-Worker-Allowed': '/',
                                 'Cache-Control': 'no-store, max-age=0'})


@app.get("/api/health")
def health():
    return {"ok": True, "version": VERSION, "mode": "paper",
            "trading_enabled": False, "autopilot_enabled": False,
            "read_only": True, "database": "postgresql",
            "research_recovery_route": True,
            # Render injects the deployment git commit when configured.
            # Missing revision is unknown, never proof the latest code is live.
            "deployed_revision": (os.getenv("RENDER_GIT_COMMIT") or "")[:12] or None,
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat()}


@app.get("/api/database/health")
def db_health(authorized: bool = Depends(token_check)):
    if not database_health():
        raise HTTPException(503, "PostgreSQL connection failed")
    return {"ok": True, "database": "postgresql", "connected": True,
            "persistent_storage": True}


@app.get("/api/account")
async def account(authorized: bool = Depends(token_check)):
    data = await alpaca_get("/v2/account")
    positions = await alpaca_get("/v2/positions")
    return {"mode": "PAPER ONLY", "account": {
        "equity": data.get("equity"), "cash": data.get("cash"),
        "buying_power": data.get("buying_power"),
        "last_equity": data.get("last_equity"), "status": data.get("status")},
        "positions": positions}


@app.get("/api/positions")
async def positions(authorized: bool = Depends(token_check)):
    data = await alpaca_get("/v2/positions")
    return {"mode": "paper", "positions": data, "count": len(data)}


@app.get("/api/orders")
async def orders(authorized: bool = Depends(token_check)):
    data = await alpaca_get("/v2/orders?status=all&limit=100")
    return {"mode": "paper", "orders": data, "count": len(data),
            "complete_history": False}


@app.get("/api/status")
async def status(authorized: bool = Depends(token_check)):
    trades, events = read_history()
    return {"mode": "PAPER ONLY", "version": VERSION, "paused": True,
            "trading_enabled": False, "autopilot_enabled": False,
            "configured": bool(os.getenv("APCA_API_KEY_ID") and os.getenv("APCA_API_SECRET_KEY")),
            "database": "postgresql",
            "settings": {"risk_pct": 0.5, "max_positions": 3,
                         "max_hold_trading_days": 5, "daily_loss_breaker_pct": 2,
                         "atr_stop_multiplier": 2,
                         "exit": "ATR trailing - disabled"},
            "trades": trades, "events": events}


def analyze_reconciliation(broker_positions, broker_orders, local_trades):
    tracked_symbols = {t["symbol"] for t in local_trades}
    broker_symbols = {p["symbol"] for p in broker_positions}
    untracked = sorted(broker_symbols - tracked_symbols)
    missing = sorted(tracked_symbols - broker_symbols)
    stop_symbols = set()

    def inspect_order(order):
        if not isinstance(order, dict):
            return
        if (order.get("type") in ("stop", "stop_limit")
                and order.get("side") == "sell"
                and order.get("status") not in
                ("filled", "canceled", "expired", "rejected")):
            symbol = order.get("symbol")
            if symbol:
                stop_symbols.add(symbol)
        for leg in order.get("legs") or []:
            inspect_order(leg)

    for order in broker_orders:
        inspect_order(order)
    without_visible_stop = sorted(broker_symbols - stop_symbols)
    warnings = []
    if untracked:
        warnings.append("Broker positions exist without matching active EDGE records.")
    if missing:
        warnings.append("Active EDGE records have no matching broker position. Pending entries may explain this.")
    if without_visible_stop:
        warnings.append("Some broker positions have no visible active sell stop in this order snapshot. Inspect Alpaca manually.")
    return {"ok": True, "mode": "paper", "read_only": True,
            "broker_position_count": len(broker_positions),
            "broker_open_order_count": len(broker_orders),
            "local_active_trade_count": len(local_trades),
            "untracked_positions": untracked,
            "missing_broker_positions": missing,
            "positions_without_visible_stop": without_visible_stop,
            "warnings": warnings,
            "note": "Diagnostic only. Order lists may be incomplete; sell-stop visibility does not establish actual protection, particularly for short positions, options, or quantity mismatches. No broker orders were changed."}


def save_reconciliation(result):
    """Save successful snapshot and new per-run findings in one transaction.

    Alerts are individual findings, not deduplicated active incidents.
    """
    now = dt.datetime.now(dt.timezone.utc)
    findings = [
        ("untracked_position", "warning", "untracked_position", symbol,
         f"Broker position {symbol} has no matching active EDGE record")
        for symbol in result["untracked_positions"]
    ] + [
        ("missing_broker_position", "warning", "missing_broker_position", symbol,
         f"EDGE record {symbol} has no matching broker position")
        for symbol in result["missing_broker_positions"]
    ] + [
        ("stop_unverified", "warning", "stop_unverified", symbol,
         f"Sell stop not visible for {symbol}; broker protection unverified")
        for symbol in result["positions_without_visible_stop"]
    ]
    try:
        with database_connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("""INSERT INTO public.edge_reconciliation_runs
                        (started_at, finished_at, status, broker, broker_positions,
                         broker_open_orders, local_active_trades, findings)
                        VALUES (%s,%s,'completed','alpaca_paper',%s,%s,%s,%s::jsonb)
                        RETURNING id""",
                        (now, now, result["broker_position_count"],
                         result["broker_open_order_count"],
                         result["local_active_trade_count"], json.dumps(result)))
                    run_id = cur.fetchone()["id"]
                    for alert_key, severity, category, symbol, message in findings:
                        cur.execute("""INSERT INTO public.edge_risk_alerts
                            (reconciliation_run_id, alert_key, severity,
                             category, message, details)
                            VALUES (%s,%s,%s,%s,%s,%s::jsonb)""",
                            (run_id, f"{alert_key}:{symbol}", severity,
                             category, message, json.dumps({"symbol": symbol})))
        return run_id, len(findings)
    except Exception:
        log.exception("Failed to persist reconciliation")
        raise HTTPException(503, "Reconciliation completed but could not be saved; results not confirmed")


@app.post("/api/reconcile")
async def reconcile(authorized: bool = Depends(token_check)):
    broker_positions = await alpaca_get("/v2/positions")
    broker_orders = await alpaca_get("/v2/orders?status=open&limit=500&nested=true")
    local_trades = active_local_trades()
    result = analyze_reconciliation(broker_positions, broker_orders, local_trades)
    run_id, alert_count = save_reconciliation(result)
    result["reconciliation_run_id"] = run_id
    result["recorded_alert_count"] = alert_count
    return result


@app.get("/api/reconciliation/history")
def reconciliation_history(limit: int = Query(20, ge=1, le=100),
                           authorized: bool = Depends(token_check)):
    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT id, started_at, finished_at, status, broker,
                    broker_positions, broker_open_orders, local_active_trades,
                    findings, error_message
                    FROM public.edge_reconciliation_runs
                    ORDER BY id DESC LIMIT %s""", (limit,))
                rows = cur.fetchall()
        return {"mode": "paper", "runs": rows, "count": len(rows)}
    except Exception:
        log.exception("Reconciliation history retrieval failed")
        raise HTTPException(503, "Reconciliation history unavailable")


@app.get("/api/alerts")
def alerts(limit: int = Query(50, ge=1, le=100),
           authorized: bool = Depends(token_check)):
    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT id, reconciliation_run_id, alert_key,
                    severity, category, message, details, status, created_at, resolved_at
                    FROM public.edge_risk_alerts ORDER BY id DESC LIMIT %s""", (limit,))
                rows = cur.fetchall()
        return {"mode": "paper", "alerts": rows, "count": len(rows),
                "note": "Per-run observations; repeated findings are not deduplicated or automatically resolved."}
    except Exception:
        log.exception("Alert retrieval failed")
        raise HTTPException(503, "Alert history unavailable")


@app.get("/api/markets")
def markets(authorized: bool = Depends(token_check)):
    return {"read_only": True, "supported_asset_classes":
            ["stock", "etf", "option", "crypto", "forex"],
            "market_data_feeds_connected": False,
            "scanner_enabled": False,
            "note": "Instrument registry only; no live market-data feed configured."}


@app.get("/api/instruments")
def instruments(asset_class: Optional[str] = Query(None),
                limit: int = Query(50, ge=1, le=100),
                authorized: bool = Depends(token_check)):
    allowed = {"stock", "etf", "option", "crypto", "forex"}
    if asset_class is not None and asset_class not in allowed:
        raise HTTPException(422, "Invalid asset class")
    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                if asset_class:
                    cur.execute("""SELECT * FROM public.edge_instruments
                        WHERE asset_class = %s ORDER BY id DESC LIMIT %s""",
                        (asset_class, limit))
                else:
                    cur.execute("SELECT * FROM public.edge_instruments ORDER BY id DESC LIMIT %s", (limit,))
                rows = cur.fetchall()
        return {"read_only": True, "instruments": rows, "count": len(rows)}
    except Exception:
        log.exception("Instrument retrieval failed")
        raise HTTPException(503, "Instrument registry unavailable")


@app.get("/api/signals")
def signals(limit: int = Query(50, ge=1, le=100),
            authorized: bool = Depends(token_check)):
    try:
        with database_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT s.*, i.symbol, i.asset_class, i.provider
                    FROM public.edge_signals s
                    JOIN public.edge_instruments i ON i.id = s.instrument_id
                    ORDER BY s.signal_time DESC LIMIT %s""", (limit,))
                rows = cur.fetchall()
        return {"read_only": True, "scanner_enabled": False,
                "signals": rows, "count": len(rows)}
    except Exception:
        log.exception("Signal retrieval failed")
        raise HTTPException(503, "Signals unavailable")


class EntryRequest(BaseModel):
    symbol: str = Field(pattern=r"^[A-Za-z]{1,5}$")
    confirm: bool = False


@app.post("/api/entry")
async def entry(request: EntryRequest, authorized: bool = Depends(token_check)):
    raise HTTPException(423, "Trading disabled in EDGE Apex v0.7B")


@app.post("/api/pause")
async def pause(authorized: bool = Depends(token_check)):
    return {"paused": True, "trading_enabled": False, "autopilot_enabled": False}


@app.post("/api/resume")
async def resume(authorized: bool = Depends(token_check)):
    raise HTTPException(423, "AutoPilot execution is disabled")


@app.get("/api/version")
def version():
    return {"name": "EDGE Apex", "version": VERSION, "mode": "paper",
            "execution": "disabled", "database": "postgresql"}


class PaperJournalEntry(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    entry_price: float = Field(gt=0)
    exit_price: float = Field(gt=0)
    quantity: int = Field(ge=1, le=1000000)
    initial_stop: float = Field(gt=0)
    entry_cost: float = Field(default=0, ge=0)
    exit_cost: float = Field(default=0, ge=0)


@app.post("/api/paper-journal/closed", status_code=201)
def add_closed_paper_trade(entry: PaperJournalEntry, authorized: bool = Depends(token_check)):
    """Save a user-entered hypothetical CLOSED trade; never submit a broker order."""
    try:
        fill = PaperFill(**entry.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with database_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO paper_trade_journal
                (symbol, entry_price, exit_price, quantity, initial_stop, entry_cost, exit_cost)
                VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id, created_at""",
                (fill.symbol.upper(), fill.entry_price, fill.exit_price,
                 fill.quantity, fill.initial_stop, fill.entry_cost, fill.exit_cost))
            saved = cur.fetchone()
    return {"mode": "PAPER_EVALUATION_ONLY", "broker_orders_enabled": False,
            "id": saved["id"], "created_at": saved["created_at"].isoformat()}


@app.get("/api/paper-journal/summary")
def paper_journal_summary(authorized: bool = Depends(token_check)):
    """Read persistent hypothetical closed fills and summarize their net performance."""
    with database_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT id, created_at, symbol, entry_price, exit_price,
                quantity, initial_stop, entry_cost, exit_cost
                FROM paper_trade_journal ORDER BY id ASC LIMIT 5000""")
            records = cur.fetchall()
    fills = [PaperFill(**{k: record[k] for k in
        ("symbol", "entry_price", "exit_price", "quantity", "initial_stop", "entry_cost", "exit_cost")})
        for record in records]
    report = evaluate_paper_fills(fills)
    for row, record in zip(report["closed_trades"], records):
        row["id"] = record["id"]
        row["created_at"] = record["created_at"].isoformat()
    report["journal_limit"] = 5000
    report["note"] = "Hypothetical user-entered fills only; results are not broker-verified."
    return report


class OpenPaperPositionRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    quantity: int = Field(ge=1, le=1000000)
    entry_price: float = Field(gt=0)
    stop: float = Field(gt=0)
    target: float = Field(gt=0)
    max_risk_dollars: float = Field(gt=0)
    max_notional_dollars: float = Field(gt=0)


class ClosePaperPositionRequest(BaseModel):
    exit_price: float = Field(gt=0)


def _paper_position_from_row(row):
    return PaperPosition(symbol=row["symbol"], quantity=row["quantity"],
        entry_price=row["entry_price"], initial_stop=row["initial_stop"],
        current_stop=row["current_stop"], target=row["target"],
        status=row["status"], exit_price=row["exit_price"], exit_reason=row["exit_reason"])


@app.post("/api/paper-positions", status_code=201)
def create_paper_position(req: OpenPaperPositionRequest, authorized: bool = Depends(token_check)):
    """Persist explicitly requested hypothetical long position; never submit orders."""
    try:
        position = open_paper_position(**req.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with database_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO paper_open_positions
                (symbol,quantity,entry_price,initial_stop,current_stop,target,status)
                VALUES (%s,%s,%s,%s,%s,%s,'OPEN') RETURNING id,created_at""",
                (position.symbol,position.quantity,position.entry_price,
                 position.initial_stop,position.current_stop,position.target))
            row=cur.fetchone()
    return {"id":row["id"],"created_at":row["created_at"].isoformat(),
            **paper_position_summary(position)}


@app.get("/api/paper-positions")
def list_paper_positions(authorized: bool = Depends(token_check)):
    with database_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT id,created_at,closed_at,symbol,quantity,entry_price,
                initial_stop,current_stop,target,status,exit_price,exit_reason
                FROM paper_open_positions ORDER BY id DESC LIMIT 500""")
            rows=cur.fetchall()
    return {"mode":"SIMULATION_ONLY","broker_orders_enabled":False,
            "positions":[{"id":row["id"],"created_at":row["created_at"].isoformat(),
                "closed_at":row["closed_at"].isoformat() if row["closed_at"] else None,
                **paper_position_summary(_paper_position_from_row(row))} for row in rows]}


@app.post("/api/paper-positions/{position_id}/close")
def close_saved_paper_position(position_id: int, req: ClosePaperPositionRequest,
                               authorized: bool = Depends(token_check)):
    """Atomic manual close of a simulated position; no market/broker calls."""
    with database_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("""SELECT id,symbol,quantity,entry_price,initial_stop,
                    current_stop,target,status,exit_price,exit_reason
                    FROM paper_open_positions WHERE id=%s FOR UPDATE""",(position_id,))
                row=cur.fetchone()
                if row is None:
                    raise HTTPException(404,"Simulated position not found")
                if row["status"]!="OPEN":
                    raise HTTPException(409,"Simulated position already closed")
                try:
                    closed=close_paper_position(_paper_position_from_row(row),exit_price=req.exit_price)
                except ValueError as exc:
                    raise HTTPException(422,str(exc)) from exc
                cur.execute("""UPDATE paper_open_positions SET status='CLOSED',
                    exit_price=%s,exit_reason='MANUAL',closed_at=NOW() WHERE id=%s""",
                    (closed.exit_price,position_id))
    return {"id":position_id,**paper_position_summary(closed),
            "caveat":"Manually entered hypothetical fill; no broker execution."}


@app.get("/api/paper-autopilot/status")
def paper_autopilot_status(authorized: bool = Depends(token_check)):
    """Read broker paper-account state without exposing credentials or submitting orders."""
    try:
        state = paper_broker_snapshot()
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        log.warning("Paper broker status unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "Alpaca paper broker unavailable") from exc
    account = state["account"]
    if not isinstance(account, dict):
        raise HTTPException(503, "Invalid paper account response")
    positions = state["positions"]
    orders = state["open_orders"]
    if any(not isinstance(item, dict) for item in positions + orders):
        raise HTTPException(503, "Invalid paper broker exposure")
    return {
        "mode": "ALPACA_PAPER", "autopilot_enabled": False,
        "automatic_order_submission_enabled": False,
        "equity": account.get("equity"),
        "buying_power": account.get("buying_power"),
        "account_status": account.get("status"),
        "market_open": state["clock"]["is_open"],
        "paper_positions": [
            {"symbol": p.get("symbol"), "qty": p.get("qty"),
             "side": p.get("side"), "market_value": p.get("market_value"),
             "unrealized_pl": p.get("unrealized_pl")}
            for p in positions],
        "paper_open_orders": [
            {"id": o.get("id"), "client_order_id": o.get("client_order_id"),
             "symbol": o.get("symbol"), "status": o.get("status"),
             "side": o.get("side"), "qty": o.get("qty")}
            for o in orders],
        "next_step": "Strategy runner and authoritative daily-loss accounting are required before auto-execution.",
    }
