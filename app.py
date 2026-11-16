
"""
EDGE Apex v0.4
Safe Testing Build

Alpaca PAPER trading only.

Features:
- Secure Alpaca paper account connection
- Authenticated dashboard endpoints
- Account equity, cash and buying power
- Broker position monitoring
- Broker order visibility
- Risk configuration display
- Server-side trading lock
- Read-only reconciliation
- Health checks

IMPORTANT:
This version NEVER creates, cancels, or
modifies broker orders.

AutoPilot execution is NOT enabled.
"""

import os
import math
import logging
import secrets
import sqlite3
import datetime as dt

from pathlib import Path
from typing import Optional

import httpx

from fastapi import (
    FastAPI,
    HTTPException,
    Header,
    Depends,
)

from fastapi.responses import FileResponse
from pydantic import BaseModel, Field


# ============================================
# CONFIGURATION
# ============================================

PAPER_URL = (
    "https://paper-api.alpaca.markets"
)

DATA_URL = (
    "https://data.alpaca.markets"
)

BASE_DIR = Path(__file__).resolve().parent

DB_PATH = os.getenv(
    "EDGE_DB_PATH",
    "edge.db"
)

# Risk settings
RISK_PER_TRADE = 0.005
MAX_POSITIONS = 3
DAILY_LOSS_LIMIT = 0.02
MAX_HOLD_DAYS = 5
ATR_STOP_MULTIPLIER = 2.0

# CRITICAL SERVER-SIDE SAFETY LOCK
TRADING_ENABLED = False

# Automatic exits are also disabled.
AUTOPILOT_ENABLED = False

# New entries remain paused.
ENTRIES_PAUSED = True

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("edge-apex")


# ============================================
# APPLICATION
# ============================================

app = FastAPI(
    title="EDGE Apex Paper Trading",
    version="0.4.0",
    description=(
        "Paper-only stock trading dashboard. "
        "Order execution disabled."
    ),
)


# ============================================
# SECURITY
# ============================================

def token_check(
    x_edge_token: Optional[str] = Header(None)
):
    expected = os.getenv(
        "EDGE_APPROVAL_TOKEN",
        ""
    )

    if not expected:
        raise HTTPException(
            status_code=503,
            detail="EDGE approval token not configured"
        )

    if not x_edge_token:
        raise HTTPException(
            status_code=401,
            detail="Approval token required"
        )

    if not secrets.compare_digest(
        expected,
        x_edge_token
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid approval token"
        )

    return True


# ============================================
# ALPACA CREDENTIALS
# ============================================

def alpaca_headers():

    key = os.getenv("APCA_API_KEY_ID")
    secret = os.getenv("APCA_API_SECRET_KEY")

    if not key or not secret:
        raise HTTPException(
            status_code=503,
            detail=(
                "Alpaca paper credentials "
                "not configured"
            )
        )

    return {
        "APCA-API-KEY-ID": key,
        "APCA-API-SECRET-KEY": secret,
        "Accept": "application/json",
    }


# ============================================
# ALPACA READ-ONLY API
# ============================================

async def alpaca_get(
    path: str,
    market_data: bool = False
):

    # Restrict internal requests to known
    # read-only Alpaca API paths.

    if not path.startswith("/v2/"):
        raise HTTPException(
            status_code=400,
            detail="Invalid API path"
        )

    base = (
        DATA_URL
        if market_data
        else PAPER_URL
    )

    url = base + path

    try:
        async with httpx.AsyncClient(
            timeout=15.0
        ) as client:

            response = await client.get(
                url,
                headers=alpaca_headers()
            )

    except httpx.RequestError:
        logger.exception(
            "Alpaca connection failed"
        )

        raise HTTPException(
            status_code=503,
            detail="Broker connection unavailable"
        )

    if response.status_code >= 400:
        logger.warning(
            "Alpaca returned HTTP %s",
            response.status_code
        )

        raise HTTPException(
            status_code=502,
            detail=(
                "Alpaca paper API returned "
                f"HTTP {response.status_code}"
            )
        )

    try:
        return response.json()

    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="Invalid broker response"
        )


# ============================================
# DATABASE
# ============================================

def connect_db():

    connection = sqlite3.connect(
        DB_PATH,
        timeout=15
    )

    connection.row_factory = sqlite3.Row

    connection.execute(
        "PRAGMA journal_mode=WAL"
    )

    connection.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            qty INTEGER NOT NULL,
            entry_ref REAL NOT NULL,
            initial_stop REAL NOT NULL,
            stop REAL NOT NULL,
            atr REAL NOT NULL,
            entry_order_id TEXT,
            stop_order_id TEXT,
            opened_at TEXT NOT NULL,
            status TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            peak REAL NOT NULL,
            last_price REAL NOT NULL
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL,
            trade_id TEXT,
            kind TEXT NOT NULL,
            detail TEXT NOT NULL
        )
    """)

    connection.commit()

    return connection


def read_local_history():

    connection = connect_db()

    try:
        trades = [
            dict(row)
            for row in connection.execute(
                """
                SELECT *
                FROM trades
                ORDER BY opened_at DESC
                LIMIT 30
                """
            )
        ]

        events = [
            dict(row)
            for row in connection.execute(
                """
                SELECT *
                FROM events
                ORDER BY id DESC
                LIMIT 30
                """
            )
        ]

        return trades, events

    finally:
        connection.close()


# ============================================
# STARTUP
# ============================================

@app.on_event("startup")
def startup():

    connection = connect_db()
    connection.close()

    logger.info(
        "EDGE Apex v0.4 started in "
        "PAPER READ-ONLY mode"
    )

    logger.info(
        "Trading execution disabled"
    )

    logger.info(
        "AutoPilot execution disabled"
    )


# ============================================
# DASHBOARD
# ============================================

@app.get(
    "/",
    include_in_schema=False
)
def home():

    dashboard = (
        BASE_DIR / "static" / "index.html"
    )

    if not dashboard.is_file():
        raise HTTPException(
            status_code=503,
            detail="Dashboard HTML file missing"
        )

    return FileResponse(
        dashboard,
        media_type="text/html"
    )


# ============================================
# HEALTH CHECK
# ============================================

@app.get("/api/health")
def health():

    return {
        "ok": True,
        "version": "0.4.0",
        "mode": "paper",
        "trading_enabled": False,
        "autopilot_enabled": False,
        "read_only": True,
        "timestamp": (
            dt.datetime.now(
                dt.timezone.utc
            ).isoformat()
        ),
    }


# ============================================
# ACCOUNT INFORMATION
# ============================================

@app.get("/api/account")
async def account(
    authorized: bool = Depends(token_check)
):

    account_data = await alpaca_get(
        "/v2/account"
    )

    positions = await alpaca_get(
        "/v2/positions"
    )

    return {
        "mode": "PAPER ONLY",
        "account": {
            "equity": account_data.get(
                "equity"
            ),
            "cash": account_data.get(
                "cash"
            ),
            "buying_power": account_data.get(
                "buying_power"
            ),
            "last_equity": account_data.get(
                "last_equity"
            ),
            "status": account_data.get(
                "status"
            ),
        },
        "positions": positions,
    }


# ============================================
# BROKER POSITIONS
# ============================================

@app.get("/api/positions")
async def positions(
    authorized: bool = Depends(token_check)
):

    data = await alpaca_get(
        "/v2/positions"
    )

    return {
        "mode": "paper",
        "positions": data,
        "count": len(data),
    }


# ============================================
# BROKER ORDERS
# ============================================

@app.get("/api/orders")
async def orders(
    authorized: bool = Depends(token_check)
):

    data = await alpaca_get(
        "/v2/orders?status=all&limit=100"
    )

    return {
        "mode": "paper",
        "orders": data,
        "count": len(data),
    }


# ============================================
# SYSTEM STATUS
# ============================================

@app.get("/api/status")
async def status(
    authorized: bool = Depends(token_check)
):

    trades, events = read_local_history()

    return {
        "mode": "PAPER ONLY",
        "version": "0.4.0",
        "paused": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "autopilot_status": (
            "DISABLED - READ ONLY"
        ),
        "configured": bool(
            os.getenv("APCA_API_KEY_ID")
            and
            os.getenv("APCA_API_SECRET_KEY")
        ),
        "settings": {
            "risk_pct": 0.5,
            "max_positions": 3,
            "max_hold_trading_days": 5,
            "daily_loss_breaker_pct": 2,
            "atr_stop_multiplier": 2,
            "exit": "ATR trailing - disabled",
        },
        "trades": trades,
        "events": events,
        "warning": (
            "Local trade history may be "
            "lost on ephemeral hosting. "
            "Broker positions must be "
            "checked separately."
        ),
    }


# ============================================
# TRADE REQUEST MODEL
# ============================================

class EntryRequest(BaseModel):

    symbol: str = Field(
        pattern=r"^[A-Za-z]{1,5}$"
    )

    confirm: bool = False


# ============================================
# ENTRY ENDPOINT - LOCKED
# ============================================

@app.post("/api/entry")
async def entry(
    request: EntryRequest,
    authorized: bool = Depends(token_check)
):

    raise HTTPException(
        status_code=423,
        detail=(
            "Trading is disabled in EDGE "
            "Apex v0.4. Backend safety "
            "verification is required."
        )
    )


# ============================================
# PAUSE ENDPOINT
# ============================================

@app.post("/api/pause")
async def pause(
    authorized: bool = Depends(token_check)
):

    return {
        "paused": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "message": (
            "Trading is locked. "
            "No automated order management "
            "is running."
        ),
    }


# ============================================
# RESUME ENDPOINT - LOCKED
# ============================================

@app.post("/api/resume")
async def resume(
    authorized: bool = Depends(token_check)
):

    raise HTTPException(
        status_code=423,
        detail=(
            "AutoPilot cannot resume "
            "in read-only testing mode"
        )
    )


# ============================================
# READ-ONLY RECONCILIATION
# ============================================

@app.post("/api/reconcile")
async def reconcile(
    authorized: bool = Depends(token_check)
):

    broker_positions = await alpaca_get(
        "/v2/positions"
    )

    broker_orders = await alpaca_get(
        "/v2/orders?status=open&limit=100"
    )

    return {
        "ok": True,
        "mode": "paper",
        "read_only": True,
        "broker_position_count": len(
            broker_positions
        ),
        "broker_open_order_count": len(
            broker_orders
        ),
        "warning": (
            "This check does not modify "
            "orders or manage exits."
        ),
    }


# ============================================
# VERSION
# ============================================

@app.get("/api/version")
def version():

    return {
        "name": "EDGE Apex",
        "version": "0.4.0",
        "environment": "paper",
        "execution": "disabled",
        "autopilot": "disabled",
    }
