"""EDGE Apex v0.8A.1: read-only Alpaca historical stock/ETF bars.

No orders, database writes, background tasks or scheduling.
"""
import datetime as dt
import logging
import math
import os
from typing import Optional

import httpx
from fastapi import APIRouter, HTTPException, Query

log = logging.getLogger("edge-apex.market-data")
router = APIRouter(prefix="/api/market-data", tags=["market-data"])
WATCHLIST = ("SPY", "QQQ", "IWM", "AAPL", "NVDA", "MSFT", "TSLA")
DATA_URL = "https://data.alpaca.markets/v2/stocks/bars"
UTC = dt.timezone.utc


def parse_bar(raw):
    try:
        stamp = raw["t"]
        parsed = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timestamp lacks timezone")
        values = {key: float(raw[key]) for key in ("o", "h", "l", "c", "v")}
        if not all(math.isfinite(value) for value in values.values()):
            raise ValueError("nonfinite value")
        if (min(values["o"], values["h"], values["l"], values["c"]) <= 0
                or values["v"] < 0 or values["h"] < values["l"]
                or values["h"] < max(values["o"], values["c"])
                or values["l"] > min(values["o"], values["c"])):
            raise ValueError("invalid OHLCV")
        return {"timestamp": parsed.isoformat(), "open": values["o"],
                "high": values["h"], "low": values["l"],
                "close": values["c"], "volume": values["v"]}
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Invalid candle from market data provider") from exc


@router.get("/watchlist")
def watchlist():
    return {"symbols": list(WATCHLIST), "asset_classes": ["stock", "etf"],
            "provider": "alpaca", "feed": "iex", "read_only": True}


@router.get("/bars")
async def bars(symbol: str = Query(..., min_length=1, max_length=8),
               timeframe: str = Query("1Day"),
               limit: int = Query(100, ge=1, le=500),
               end: Optional[dt.datetime] = Query(None)):
    symbol = symbol.strip().upper()
    if symbol not in WATCHLIST:
        raise HTTPException(422, "Symbol is not in the v0.8A watchlist")
    if timeframe not in ("1Day", "1Hour", "15Min"):
        raise HTTPException(422, "Supported timeframes: 1Day, 1Hour, 15Min")
    if end is not None and end.tzinfo is None:
        raise HTTPException(422, "End timestamp must include a timezone")

    key = os.getenv("APCA_API_KEY_ID", "")
    secret = os.getenv("APCA_API_SECRET_KEY", "")
    if not key or not secret:
        raise HTTPException(503, "Alpaca market-data credentials missing")

    now = dt.datetime.now(UTC)
    effective_end = end.astimezone(UTC) if end is not None else now
    if effective_end > now:
        raise HTTPException(422, "End timestamp cannot be in the future")

    # A finite window makes history requests predictable. The limits below
    # are deliberately generous; pagination is needed for larger histories.
    lookback_days = {"1Day": 540, "1Hour": 90, "15Min": 30}[timeframe]
    start = effective_end - dt.timedelta(days=lookback_days)
    params = {
        "symbols": symbol,
        "timeframe": timeframe,
        "start": start.isoformat(),
        "end": effective_end.isoformat(),
        "limit": limit,
        "feed": "iex",
        "adjustment": "raw",
        "sort": "asc",
    }
    headers = {
        "APCA-API-KEY-ID": key,
        "APCA-API-SECRET-KEY": secret,
        "Accept": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(DATA_URL, params=params, headers=headers)
    except httpx.RequestError:
        log.exception("Alpaca historical bars request failed")
        raise HTTPException(503, "Market-data provider unavailable")

    if response.status_code >= 400:
        # Only status is logged; no credentials, provider body, or request URL.
        log.warning("Alpaca market-data HTTP %s", response.status_code)
        if response.status_code in (401, 403):
            raise HTTPException(502, "Alpaca market-data access denied; check provider credentials and feed permissions")
        if response.status_code == 422:
            raise HTTPException(502, "Alpaca rejected historical request parameters")
        if response.status_code == 429:
            raise HTTPException(503, "Alpaca market-data rate limit reached")
        raise HTTPException(502, f"Market-data provider returned HTTP {response.status_code}")

    try:
        payload = response.json()
        raw_bars = payload.get("bars", {}).get(symbol, [])
        if not isinstance(raw_bars, list):
            raise ValueError("bars not a list")
        parsed = [parse_bar(item) for item in raw_bars]
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(502, "Invalid historical candle response")

    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "feed": "iex",
        "adjustment": "raw",
        "read_only": True,
        "count": len(parsed),
        "bars": parsed,
        "next_page_token": payload.get("next_page_token"),
        "window_start": start.isoformat(),
        "window_end": effective_end.isoformat(),
        "note": "IEX is not consolidated market coverage. This response may be partial if next_page_token is set. No trades or database writes.",
    }
