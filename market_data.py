
"""EDGE Apex v0.8B.4 — authenticated, read-only market intelligence.

Provides watchlist, dynamic asset discovery, historical bars, and
technical analysis with explainable opportunity scores.
No orders, database writes, background tasks, or scheduling.
"""
import datetime as dt
import logging
import math
import os
from typing import Optional

import httpx
from fastapi import APIRouter, HTTPException, Query

from technical_analysis import analyze_bars, _atr
from trade_plans import build_breakout_plan
from historical_breakout_simulation import backtest_breakouts
from opportunity_scoring import score_opportunities

log = logging.getLogger("edge-apex.market-data")
router = APIRouter(prefix="/api/market-data", tags=["market-data"])
WATCHLIST = ("SPY", "QQQ", "IWM", "AAPL", "NVDA", "MSFT", "TSLA")
DATA_URL = "https://data.alpaca.markets/v2/stocks/bars"
ASSETS_URL = "https://paper-api.alpaca.markets/v2/assets"
UTC = dt.timezone.utc


def _credentials():
    key = os.getenv("APCA_API_KEY_ID", "")
    secret = os.getenv("APCA_API_SECRET_KEY", "")
    if not key or not secret:
        raise HTTPException(503, "Alpaca credentials missing")
    return {
        "APCA-API-KEY-ID": key,
        "APCA-API-SECRET-KEY": secret,
        "Accept": "application/json",
    }


def parse_bar(raw):
    try:
        stamp = raw["t"]
        parsed = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timestamp lacks timezone")
        values = {key: float(raw[key]) for key in ("o", "h", "l", "c", "v")}
        if not all(math.isfinite(value) for value in values.values()):
            raise ValueError("nonfinite value")
        if (
            min(values["o"], values["h"], values["l"], values["c"]) <= 0
            or values["v"] < 0
            or values["h"] < values["l"]
            or values["h"] < max(values["o"], values["c"])
            or values["l"] > min(values["o"], values["c"])
        ):
            raise ValueError("invalid OHLCV")
        return {
            "timestamp": parsed.isoformat(),
            "open": values["o"],
            "high": values["h"],
            "low": values["l"],
            "close": values["c"],
            "volume": values["v"],
        }
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Invalid candle from market data provider") from exc


@router.get("/watchlist")
def watchlist():
    return {
        "symbols": list(WATCHLIST),
        "asset_classes": ["stock", "etf"],
        "provider": "alpaca",
        "feed": "iex",
        "read_only": True,
    }


@router.get("/bars")
async def bars(
    symbol: str = Query(..., min_length=1, max_length=32),
    timeframe: str = Query("1Day"),
    limit: int = Query(100, ge=1, le=500),
    end: Optional[dt.datetime] = Query(None),
):
    symbol = symbol.strip().upper()
    if not symbol or not all(
        ch.isascii() and (ch.isalnum() or ch in ".-") for ch in symbol
    ):
        raise HTTPException(422, "Invalid symbol format")
    if timeframe not in ("1Day", "1Hour", "15Min"):
        raise HTTPException(422, "Supported timeframes: 1Day, 1Hour, 15Min")
    if end is not None and end.tzinfo is None:
        raise HTTPException(422, "End timestamp must include a timezone")

    headers = _credentials()
    now = dt.datetime.now(UTC)
    effective_end = end.astimezone(UTC) if end is not None else now
    if effective_end > now:
        raise HTTPException(422, "End timestamp cannot be in the future")

    lookback_days = {"1Day": 540, "1Hour": 90, "15Min": 30}[timeframe]
    start = effective_end - dt.timedelta(days=lookback_days)

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            asset_response = await client.get(
                ASSETS_URL + "/" + symbol, headers=headers
            )
            if asset_response.status_code == 404:
                raise HTTPException(422, "Symbol not found in Alpaca")
            if asset_response.status_code >= 400:
                log.warning("Alpaca asset lookup HTTP %s", asset_response.status_code)
                raise HTTPException(503, "Asset validation unavailable")
            try:
                asset = asset_response.json()
                if not isinstance(asset, dict):
                    raise ValueError("Invalid asset")
            except (ValueError, TypeError):
                raise HTTPException(502, "Invalid asset lookup response")
            if (
                asset.get("class") != "us_equity"
                or asset.get("status") != "active"
                or not asset.get("tradable", False)
                or not isinstance(asset.get("symbol"), str)
                or asset["symbol"].upper() != symbol
            ):
                raise HTTPException(422, "Symbol is not an eligible US equity")

            response = await client.get(
                DATA_URL,
                params={
                    "symbols": symbol,
                    "timeframe": timeframe,
                    "start": start.isoformat(),
                    "end": effective_end.isoformat(),
                    "limit": limit,
                    "feed": "iex",
                    "adjustment": "raw",
                    "sort": "desc",
                },
                headers=headers,
            )
    except httpx.RequestError:
        log.exception("Market data request failed")
        raise HTTPException(503, "Alpaca provider unavailable")

    if response.status_code >= 400:
        log.warning("Alpaca market data HTTP %s", response.status_code)
        if response.status_code == 429:
            raise HTTPException(503, "Alpaca rate limit reached")
        if response.status_code in (401, 403):
            raise HTTPException(502, "Alpaca data access denied")
        raise HTTPException(
            502, f"Market-data provider returned HTTP {response.status_code}"
        )

    try:
        payload = response.json()
        raw_bars = payload.get("bars", {}).get(symbol, [])
        if not isinstance(raw_bars, list):
            raise ValueError("Invalid bars list")
        parsed = [parse_bar(item) for item in raw_bars]
        parsed.sort(key=lambda item: item["timestamp"])
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(502, "Invalid historical candle response")

    return {
        "version": "0.8B.4",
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
        "first_bar": parsed[0]["timestamp"] if parsed else None,
        "latest_bar": parsed[-1]["timestamp"] if parsed else None,
        "note": (
            "IEX-only historical data. Provider pagination may apply. "
            "No trading or database writes."
        ),
    }


@router.get("/universe")
async def market_universe(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    headers = _credentials()
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(
                ASSETS_URL,
                params={"status": "active", "asset_class": "us_equity"},
                headers=headers,
            )
    except httpx.RequestError:
        log.exception("Asset discovery failed")
        raise HTTPException(503, "Asset directory unavailable")
    if response.status_code >= 400:
        log.warning("Alpaca asset directory HTTP %s", response.status_code)
        raise HTTPException(502, "Asset directory request failed")

    try:
        assets = response.json()
        if not isinstance(assets, list):
            raise ValueError("Unexpected asset response")
        eligible = []
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            if asset.get("status") != "active":
                continue
            if asset.get("class") != "us_equity":
                continue
            if not asset.get("tradable", False):
                continue
            symbol = asset.get("symbol")
            if not isinstance(symbol, str) or not symbol:
                continue
            eligible.append({
                "symbol": symbol,
                "name": asset.get("name", ""),
                "exchange": asset.get("exchange"),
                "fractionable": asset.get("fractionable", False),
                "shortable": asset.get("shortable", False),
            })
        eligible.sort(key=lambda item: item["symbol"])
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(502, "Invalid asset directory response")

    page = eligible[offset:offset + limit]
    return {
        "version": "0.8B.4",
        "provider": "alpaca",
        "market": "us_equity",
        "read_only": True,
        "total_eligible": len(eligible),
        "returned": len(page),
        "offset": offset,
        "limit": limit,
        "next_offset": offset + limit if offset + limit < len(eligible) else None,
        "assets": page,
        "note": "Discovery only. No trading, scanning, orders, or database writes.",
    }


@router.get("/analyze")
async def analyze_symbol(
    symbol: str = Query(..., min_length=1, max_length=32),
    timeframe: str = Query("1Day"),
):
    if timeframe != "1Day":
        raise HTTPException(422, "Technical analysis currently supports 1Day only")

    result = await bars(symbol=symbol, timeframe=timeframe, limit=100, end=None)
    candles = result["bars"]
    if not candles:
        raise HTTPException(422, "No historical candles available")

    latest_stamp = dt.datetime.fromisoformat(candles[-1]["timestamp"])
    age = dt.datetime.now(UTC) - latest_stamp
    if age > dt.timedelta(days=7):
        raise HTTPException(503, "Historical candles are stale; analysis unavailable")
    if len(candles) < 51:
        raise HTTPException(422, "Insufficient historical candles for analysis")

    try:
        indicators = analyze_bars(candles)
        opportunities = score_opportunities(indicators)
    except ValueError as exc:
        raise HTTPException(422, str(exc))

    return {
        "version": "0.8B.4",
        "symbol": symbol.strip().upper(),
        "timeframe": timeframe,
        "read_only": True,
        "feed": result["feed"],
        "indicators": indicators,
        "opportunities": opportunities,
        "note": (
            "Technical analysis and heuristic opportunity scores only. "
            "No trading, orders, or database writes."
        ),
    }


@router.get("/trade-plan")
async def stock_trade_plan(
    symbol: str = Query(..., min_length=1, max_length=32),
    hypothetical_equity: float = Query(10000.0, gt=0, le=100000000),
):
    """Read-only, explicitly gated breakout research plan from Alpaca daily bars.

    Hypothetical equity is NOT linked to the user's brokerage account.
    The resistance is the highest high of the 20 *prior* completed daily bars,
    excluding the latest bar to prevent current-bar resistance leakage.
    """
    result = await bars(symbol=symbol, timeframe="1Day", limit=100, end=None)
    candles = result["bars"]
    if len(candles) < 51:
        raise HTTPException(422, "Insufficient daily bars for trade planning")
    latest = candles[-1]
    age = dt.datetime.now(UTC) - dt.datetime.fromisoformat(latest["timestamp"])
    if age > dt.timedelta(days=7):
        raise HTTPException(503, "Historical candles stale; no plan available")
    prior_resistance = max(bar["high"] for bar in candles[-21:-1])
    volatility = _atr(candles)
    if volatility is None or volatility <= 0:
        raise HTTPException(422, "Valid ATR unavailable")
    try:
        plan = build_breakout_plan(
            symbol=result["symbol"], latest_close=latest["close"],
            resistance=prior_resistance, atr=volatility,
            account_equity=hypothetical_equity,
            evidence_confirmed=False, backtest_validated=False,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "symbol": result["symbol"], "read_only": True,
        "trading_enabled": False, "status": "NO_TRADE",
        "data_source": "Alpaca IEX daily bars",
        "latest_bar": latest["timestamp"],
        "latest_close": latest["close"],
        "prior_20_day_resistance": prior_resistance,
        "atr_14": round(volatility, 4),
        "hypothetical_equity": hypothetical_equity,
        "plan": plan.to_dict(),
        "caveat": "Illustrative plan only. No proven edge, execution, slippage allowance or broker authorization.",
    }


@router.get("/breakout-backtest")
async def stock_breakout_backtest(
    symbol: str = Query(..., min_length=1, max_length=32),
    limit: int = Query(500, ge=100, le=500),
):
    """Read-only historical breakout research from actual Alpaca daily candles.

    No order execution, broker access beyond the existing market-data reader,
    strategy optimization, or guarantee of profitability.
    """
    result = await bars(symbol=symbol, timeframe="1Day", limit=limit, end=None)
    candles = result["bars"]
    if len(candles) < 100:
        raise HTTPException(422, "At least 100 historical daily candles required")
    latest_stamp = dt.datetime.fromisoformat(candles[-1]["timestamp"])
    if dt.datetime.now(UTC) - latest_stamp > dt.timedelta(days=7):
        raise HTTPException(503, "Historical candles stale; backtest unavailable")
    try:
        report = backtest_breakouts(candles)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "symbol": result["symbol"], "timeframe": "1Day",
        "data_source": "Alpaca IEX historical daily bars",
        "historical_bar_count": len(candles),
        "first_bar": candles[0]["timestamp"],
        "last_bar": candles[-1]["timestamp"],
        "read_only": True, "trading_enabled": False,
        **report,
        "note": "Research-only simulation. Historical screens are not a prediction or authorization to trade.",
    }
