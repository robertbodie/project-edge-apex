"""Authenticated, read-only Coinbase hourly technical analysis endpoint."""
import datetime as dt
import logging

import httpx
from fastapi import APIRouter, HTTPException, Query

from technical_engine import analyze_technical_bars, ema_series

router = APIRouter(prefix="/api/crypto", tags=["crypto-technical"])
ALLOWED_PAIRS = ("BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "ADA-USD")
log = logging.getLogger("edge-apex.crypto-technical")


def normalize_candles(raw, now):
    if not isinstance(raw, list):
        raise ValueError("Invalid candle payload")
    candles = {}
    for row in raw:
        if not isinstance(row, list) or len(row) < 6:
            continue
        try:
            ts, low, high, opened, close, volume = [float(v) for v in row[:6]]
        except (TypeError, ValueError, OverflowError):
            continue
        if not (ts.is_integer() and ts + 3600 <= now.timestamp()
                and ts >= now.timestamp() - 14 * 86400):
            continue
        candles[int(ts)] = {"timestamp": int(ts), "open": opened, "high": high,
                            "low": low, "close": close, "volume": volume}
    bars = [candles[t] for t in sorted(candles)]
    if len(bars) < 51:
        raise ValueError("Insufficient completed candles")
    if now.timestamp() - (bars[-1]["timestamp"] + 3600) > 3 * 3600:
        raise ValueError("Stale hourly candles")
    if any(b["timestamp"] - a["timestamp"] != 3600
           for a, b in zip(bars[-51:], bars[-50:])):
        raise ValueError("Recent hourly candle gaps")
    return bars


@router.get("/technical")
async def technical(pair: str = Query("BTC-USD")):
    if pair not in ALLOWED_PAIRS:
        raise HTTPException(422, "Unsupported crypto pair")
    now = dt.datetime.now(dt.timezone.utc)
    try:
        async with httpx.AsyncClient(timeout=15, headers={
            "Accept": "application/json", "User-Agent": "EDGE-Apex-Research/2.0"
        }) as client:
            response = await client.get(
                f"https://api.exchange.coinbase.com/products/{pair}/candles",
                params={"granularity": 3600},
            )
            response.raise_for_status()
            bars = normalize_candles(response.json(), now)
            result = analyze_technical_bars(bars)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError):
        log.warning("Technical data unavailable for %s", pair)
        raise HTTPException(503, "Recent validated technical data unavailable")
    return {
        "pair": pair, "provider": "Coinbase Exchange public API",
        "timeframe": "1h", "retrieved_at": now.isoformat(),
        "last_complete_candle": dt.datetime.fromtimestamp(
            bars[-1]["timestamp"], dt.timezone.utc
        ).isoformat(),
        "read_only": True, "trading_enabled": False,
        "indicators": result,
    }


@router.get("/chart")
async def chart(pair: str = Query("BTC-USD"), limit: int = Query(100, ge=51, le=200)):
    """Validated completed hourly candles with aligned EMA overlays for charts."""
    if pair not in ALLOWED_PAIRS:
        raise HTTPException(422, "Unsupported crypto pair")
    now = dt.datetime.now(dt.timezone.utc)
    try:
        async with httpx.AsyncClient(timeout=15, headers={
            "Accept": "application/json", "User-Agent": "EDGE-Apex-Research/2.3"
        }) as client:
            response = await client.get(
                f"https://api.exchange.coinbase.com/products/{pair}/candles",
                params={"granularity": 3600},
            )
            response.raise_for_status()
            bars = normalize_candles(response.json(), now)
            # Require the full returned chart window to be contiguous.
            selected = bars[-limit:]
            if any(b["timestamp"] - a["timestamp"] != 3600
                   for a, b in zip(selected, selected[1:])):
                raise ValueError("Chart candle gaps")
            analyze_technical_bars(selected)
            closes = [bar["close"] for bar in selected]
            ema12 = ema_series(closes, 12)
            ema26 = ema_series(closes, 26)
            candles = []
            for i, bar in enumerate(selected):
                candles.append({
                    **bar,
                    "ema12": round(ema12[i - 11], 4) if i >= 11 else None,
                    "ema26": round(ema26[i - 25], 4) if i >= 25 else None,
                })
    except (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError):
        log.warning("Chart data unavailable for %s", pair)
        raise HTTPException(503, "Recent validated chart data unavailable")
    return {
        "pair": pair, "provider": "Coinbase Exchange public API",
        "timeframe": "1h", "retrieved_at": now.isoformat(),
        "read_only": True, "trading_enabled": False,
        "candles": candles,
    }
