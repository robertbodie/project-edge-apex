
"""EDGE Apex v0.8B.5 — read-only batch opportunity scanner."""

import asyncio
import datetime as dt
import logging
import os

import httpx
from fastapi import APIRouter, HTTPException, Query

from market_data import parse_bar
from technical_analysis import analyze_bars
from opportunity_scoring import score_opportunities

router = APIRouter(prefix="/api/scanner", tags=["scanner"])
log = logging.getLogger("edge-apex.scanner")

UTC = dt.timezone.utc
ASSETS_URL = "https://paper-api.alpaca.markets/v2/assets"
BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
MAX_BATCH = 10


def _headers():
    key = os.getenv("APCA_API_KEY_ID", "")
    secret = os.getenv("APCA_API_SECRET_KEY", "")

    if not key or not secret:
        raise HTTPException(503, "Alpaca credentials missing")

    return {
        "APCA-API-KEY-ID": key,
        "APCA-API-SECRET-KEY": secret,
        "Accept": "application/json",
    }


def _valid_symbol(symbol):
    return (
        isinstance(symbol, str)
        and 1 <= len(symbol) <= 32
        and all(
            ch.isascii() and (ch.isalnum() or ch in ".-")
            for ch in symbol
        )
    )


async def _scan_one(
    client, symbol, headers, start, end, semaphore
):
    async with semaphore:
        try:
            response = await client.get(
                BARS_URL,
                params={
                    "symbols": symbol,
                    "timeframe": "1Day",
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "limit": 100,
                    "feed": "iex",
                    "adjustment": "raw",
                    "sort": "desc",
                },
                headers=headers,
            )

            if response.status_code != 200:
                return {
                    "symbol": symbol,
                    "status": "provider_error",
                    "http_status": response.status_code,
                }

            payload = response.json()

            if not isinstance(payload, dict):
                raise ValueError("Invalid provider response")

            raw = payload.get("bars", {}).get(symbol, [])

            if not isinstance(raw, list):
                raise ValueError("Invalid candles")

            candles = sorted(
                (parse_bar(bar) for bar in raw),
                key=lambda bar: bar["timestamp"],
            )

            if len(candles) < 51:
                return {
                    "symbol": symbol,
                    "status": "insufficient_history",
                    "bars": len(candles),
                }

            timestamps = [
                dt.datetime.fromisoformat(bar["timestamp"])
                for bar in candles
            ]

            if len(set(timestamps)) != len(timestamps):
                return {
                    "symbol": symbol,
                    "status": "duplicate_candles",
                }

            latest = timestamps[-1]

            if (
                latest > end + dt.timedelta(minutes=5)
                or end - latest > dt.timedelta(days=7)
            ):
                return {
                    "symbol": symbol,
                    "status": "stale_data",
                    "latest_bar": latest.isoformat(),
                }

            indicators = analyze_bars(candles)
            scored = score_opportunities(indicators)

            return {
                "symbol": symbol,
                "status": "analyzed",
                "latest_bar": latest.isoformat(),
                "latest_close": indicators["latest_close"],
                "best_strategy": scored["best_strategy"],
                "best_score": scored["best_score"],
                "qualified": scored["qualified"],
                "qualified_strategies": scored[
                    "qualified_strategies"
                ],
                "all_strategies": scored["all_strategies"],
                "bars_analyzed": len(candles),
            }

        except (
            httpx.RequestError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ) as exc:
            log.warning(
                "Scan failed for %s: %s",
                symbol,
                type(exc).__name__,
            )

            return {
                "symbol": symbol,
                "status": "analysis_error",
            }


@router.get("/batch")
async def scan_batch(
    offset: int = Query(0, ge=0),
    limit: int = Query(5, ge=1, le=MAX_BATCH),
    minimum_score: int = Query(80, ge=80, le=100),
):
    """Scan one alphabetical batch of eligible US equities."""

    headers = _headers()

    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            assets_response = await client.get(
                ASSETS_URL,
                params={
                    "status": "active",
                    "asset_class": "us_equity",
                },
                headers=headers,
            )

            if assets_response.status_code != 200:
                raise HTTPException(
                    503, "Asset directory unavailable"
                )

            assets = assets_response.json()

            if not isinstance(assets, list):
                raise HTTPException(
                    502, "Invalid asset directory response"
                )

            symbols = sorted({
                asset["symbol"].upper()
                for asset in assets
                if isinstance(asset, dict)
                and asset.get("status") == "active"
                and asset.get("class") == "us_equity"
                and asset.get("tradable") is True
                and _valid_symbol(asset.get("symbol"))
            })

            selected = symbols[offset:offset + limit]

            end = dt.datetime.now(UTC)
            start = end - dt.timedelta(days=540)
            semaphore = asyncio.Semaphore(3)

            results = await asyncio.gather(*[
                _scan_one(
                    client,
                    symbol,
                    headers,
                    start,
                    end,
                    semaphore,
                )
                for symbol in selected
            ])

    except httpx.RequestError:
        log.exception("Scanner provider unavailable")
        raise HTTPException(
            503, "Scanner provider unavailable"
        )

    analyzed = [
        result for result in results
        if result["status"] == "analyzed"
    ]

    ranked = sorted(
        analyzed,
        key=lambda result: (
            -result["best_score"],
            result["symbol"],
        ),
    )

    qualified = [
        result for result in ranked
        if result["best_score"] >= minimum_score
    ]

    failures = [
        result for result in results
        if result["status"] != "analyzed"
    ]

    return {
        "version": "0.8B.5",
        "read_only": True,
        "market": "us_equity",
        "strategy": "balanced",
        "maximum_share_price": None,
        "minimum_score": minimum_score,
        "total_eligible": len(symbols),
        "offset": offset,
        "requested": limit,
        "selected": len(selected),
        "analyzed": len(analyzed),
        "failed": len(failures),
        "qualified_count": len(qualified),
        "next_offset": (
            offset + len(selected)
            if offset + len(selected) < len(symbols)
            else None
        ),
        "leaderboard": qualified,
        "all_analyzed": ranked,
        "failures": failures,
        "note": (
            "One bounded batch only. "
            "IEX is partial market coverage. "
            "Scores are heuristics, not probabilities. "
            "No trades or database writes."
        ),
    }
