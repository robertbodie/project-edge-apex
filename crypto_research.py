"""EDGE Apex v0.4: read-only, descriptive crypto momentum research.

Public Coinbase Exchange hourly candles; no accounts, orders, AI predictions,
or backtested trading claims. Missing/stale observations never become signals.
"""
import asyncio
import datetime as dt
import logging
import math
import statistics

import httpx
from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/crypto", tags=["crypto-research"])
PAIRS = ("BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "ADA-USD", "AVAX-USD", "LINK-USD", "DOGE-USD", "LTC-USD", "BCH-USD")
MAX_CONCURRENT_REQUESTS = 4
GRANULARITY = 3600
MAX_CANDLE_AGE_HOURS = 3
log = logging.getLogger("edge-apex.crypto-research")


def indicators(raw, now=None):
    """Pure function, independently testable without network or credentials."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if not isinstance(raw, list):
        raise ValueError("Invalid candle response")
    candles = {}
    for item in raw:
        if not isinstance(item, list) or len(item) < 6:
            continue
        try:
            ts, low, high, opened, close, volume = (float(x) for x in item[:6])
        except (ValueError, TypeError, OverflowError):
            continue
        if not all(math.isfinite(x) for x in (ts, low, high, opened, close, volume)):
            continue
        if close <= 0 or opened <= 0 or low <= 0 or high < low or volume < 0:
            continue
        if not (low <= close <= high and low <= opened <= high):
            continue
        if ts > now.timestamp() or ts < now.timestamp() - 14 * 86400:
            continue
        candles[int(ts)] = (int(ts), low, high, opened, close, volume)
    ordered = [candles[k] for k in sorted(candles)]
    # Ignore the current, potentially incomplete hourly candle.
    complete = [c for c in ordered if c[0] + GRANULARITY <= now.timestamp()]
    if len(complete) < 50:
        raise ValueError("Insufficient valid hourly candles (need 50)")
    if (now.timestamp() - (complete[-1][0] + GRANULARITY)) > MAX_CANDLE_AGE_HOURS * 3600:
        raise ValueError("Historical candles are stale")
    # Sparse public candles can omit hours without trades. Require recent continuity.
    recent = complete[-25:]
    if any(b[0] - a[0] != GRANULARITY for a, b in zip(recent, recent[1:])):
        raise ValueError("Gaps in recent hourly candles")
    closes = [c[4] for c in complete]
    volumes = [c[5] for c in complete]
    current = closes[-1]
    momentum_24h_pct = (current / closes[-25] - 1) * 100
    sma20 = statistics.mean(closes[-20:])
    changes = [closes[i] - closes[i - 1] for i in range(len(closes) - 14, len(closes))]
    gain = sum(max(x, 0) for x in changes) / 14
    loss = sum(max(-x, 0) for x in changes) / 14
    rsi14 = 50.0 if gain == 0 and loss == 0 else (100.0 if loss == 0 else 100 - 100 / (1 + gain / loss))
    prior_high20 = max(c[2] for c in complete[-21:-1])
    vol_avg20 = statistics.mean(volumes[-21:-1])
    relative_volume = volumes[-1] / vol_avg20 if vol_avg20 > 0 else None
    # Labels describe conditions; they are NOT predictions or buy signals.
    above_sma = current > sma20
    breakout = current > prior_high20
    conditions = {
        "above_sma20": above_sma,
        "above_prior_20h_high": breakout,
        "positive_24h_momentum": momentum_24h_pct > 0,
        "rsi14_between_45_and_70": 45 <= rsi14 <= 70,
        "relative_volume_at_least_1_2": relative_volume is not None and relative_volume >= 1.2,
    }
    return {
        "last_complete_candle": dt.datetime.fromtimestamp(complete[-1][0], dt.timezone.utc).isoformat(),
        "sample_candles": len(complete),
        "close_usd": round(current, 6),
        "momentum_24h_pct": round(momentum_24h_pct, 2),
        "sma20_usd": round(sma20, 6),
        "rsi14": round(rsi14, 2),
        "prior_high20_usd": round(prior_high20, 6),
        "relative_volume": round(relative_volume, 2) if relative_volume is not None else None,
        "conditions": conditions,
        "conditions_met": sum(conditions.values()),
        "conditions_total": len(conditions),
        "classification": "descriptive_breakout" if breakout else ("positive_momentum" if above_sma and momentum_24h_pct > 0 else "no_setup"),
    }


def rank_assets(results):
    """Sort analyzed assets by descriptive condition coverage; ties share rank."""
    ranked = sorted(results, key=lambda x: (
        x["status"] != "analyzed", -x.get("conditions_met", 0), x["pair"]
    ))
    for item in ranked:
        if item["status"] == "analyzed":
            item["rank"] = 1 + sum(
                other["status"] == "analyzed" and other["conditions_met"] > item["conditions_met"]
                for other in ranked
            )
    return ranked


@router.get("/scan")
async def scan():
    """Fetch bounded public hourly candles and return ranked descriptive metrics."""
    now = dt.datetime.now(dt.timezone.utc)
    limiter = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
    async with httpx.AsyncClient(timeout=15.0, headers={
        "Accept": "application/json", "User-Agent": "EDGE-Apex-Research/0.4"
    }) as client:
        async def one(pair):
            try:
                async with limiter:
                    response = await client.get(
                        "https://api.exchange.coinbase.com/products/" + pair + "/candles",
                        params={"granularity": GRANULARITY},
                    )
                response.raise_for_status()
                result = indicators(response.json(), now=now)
                return {"pair": pair, "status": "analyzed", **result}
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                log.warning("Crypto scan unavailable for %s: %s", pair, type(exc).__name__)
                return {"pair": pair, "status": "unavailable", "reason": "Insufficient, stale, or unavailable market data"}
        results = await asyncio.gather(*(one(pair) for pair in PAIRS))
    analyzed = sum(x["status"] == "analyzed" for x in results)
    results = rank_assets(results)
    if analyzed == 0:
        raise HTTPException(503, "No valid recent crypto candle data available")
    return {
        "provider": "Coinbase Exchange public API",
        "source": "public_hourly_candles_not_portfolio",
        "retrieved_at": now.isoformat(),
        "timeframe": "1h",
        "analyzed_count": analyzed,
        "requested_count": len(PAIRS),
        "ranking_basis": "Number of five descriptive conditions met; ties share rank. Not a trading performance ranking.",
        "unavailable_count": len(results) - analyzed,
        "assets": results,
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "methodology": "Five equally weighted descriptive conditions. Not a probability, forecast, validated strategy, or trade recommendation.",
    }
