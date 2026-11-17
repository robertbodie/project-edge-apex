"""EDGE Apex v1.4.5 — bounded, read-only multi-symbol breakout radar.

Uses the existing v1.4.4 breakout classifier without changing its rules.
No order placement, portfolio actions, persistence, scheduling, or AI claims.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import re
from fastapi import APIRouter, HTTPException, Query
from breakout_intelligence import classify_breakout
from market_data import bars as fetch_bars

router = APIRouter(prefix="/api/breakout", tags=["breakout-radar"])
VERSION = "1.4.5"
MAX_SYMBOLS = 8
MAX_CONCURRENT = 3
DEFAULT_SYMBOLS = "AAPL,MSFT,NVDA,AMZN,META,JPM,XOM,SPY"
STAGE_ORDER = {
    "developing": 0,
    "confirmed_breakout": 1,
    "retest_candidate": 2,
    "unconfirmed_breakout": 3,
    "no_setup": 4,
}


def parse_symbols(raw: str) -> list[str]:
    symbols = [s.strip().upper() for s in raw.split(",")]
    if not symbols or any(not re.fullmatch(r"[A-Z0-9.-]{1,15}", s) for s in symbols):
        raise HTTPException(422, "Provide comma-separated ticker symbols (1–15 characters each)")
    if len(symbols) > MAX_SYMBOLS:
        raise HTTPException(422, f"Maximum {MAX_SYMBOLS} symbols per request")
    if len(set(symbols)) != len(symbols):
        raise HTTPException(422, "Duplicate symbols are not allowed")
    return symbols


def _rank_key(item: dict):
    # Ranking is a research queue, not a forecast or a probability of profit.
    stage = item["stage"]
    distance = item["distance_to_resistance_percent"]
    near_distance = abs(distance) if distance is not None else float("inf")
    return (
        STAGE_ORDER.get(stage, 99),
        -item["conditions_met"],
        near_distance,
        -item["existing_breakout_strategy"]["score"],
        item["symbol"],
    )


@router.get("/radar")
async def breakout_radar(
    symbols: str = Query(DEFAULT_SYMBOLS, min_length=1, max_length=160),
    include_no_setup: bool = Query(False),
):
    """Scan up to eight explicitly selected symbols; no whole-market claim."""
    selected = parse_symbols(symbols)
    semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    async def inspect(symbol: str):
        async with semaphore:
            try:
                result = await fetch_bars(symbol=symbol, timeframe="1Day", limit=100, end=None)
                candles = result.get("bars") or []
                if len(candles) < 75:
                    return None, {"symbol": symbol, "reason": "insufficient_daily_candles"}
                assessment = classify_breakout(candles)
                stamp = dt.datetime.fromisoformat(assessment["as_of"].replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    return None, {"symbol": symbol, "reason": "unverifiable_bar_timestamp"}
                age = dt.datetime.now(dt.timezone.utc) - stamp.astimezone(dt.timezone.utc)
                if age < dt.timedelta(0) or age > dt.timedelta(days=7):
                    return None, {"symbol": symbol, "reason": "stale_or_future_daily_candle"}
                assessment.update({
                    "symbol": symbol,
                    "feed": result.get("feed"),
                    "adjustment": result.get("adjustment"),
                    "bars_used": len(candles),
                })
                return assessment, None
            except HTTPException as exc:
                # Avoid leaking upstream details or authentication information.
                return None, {"symbol": symbol, "reason": "market_data_unavailable", "http_status": exc.status_code}
            except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError):
                return None, {"symbol": symbol, "reason": "invalid_or_incompatible_market_data"}

    outcomes = await asyncio.gather(*(inspect(symbol) for symbol in selected))
    assessed = [item for item, error in outcomes if item is not None]
    errors = [error for item, error in outcomes if error is not None]
    ranked = sorted(
        (item for item in assessed if include_no_setup or item["stage"] != "no_setup"),
        key=_rank_key,
    )
    counts = {stage: sum(item["stage"] == stage for item in assessed) for stage in STAGE_ORDER}
    return {
        "version": VERSION,
        "status": "complete" if not errors else "partial" if assessed else "unavailable",
        "requested_symbols": selected,
        "requested_count": len(selected),
        "analyzed_count": len(assessed),
        "candidate_count": sum(item["stage"] != "no_setup" for item in assessed),
        "returned_count": len(ranked),
        "stage_counts": counts,
        "ranked_candidates": ranked,
        "failures": errors,
        "ranking_method": "stage_priority_then_conditions_then_distance_v1",
        "data_limitations": [
            "Only the explicitly requested symbols were checked; not a market-wide scan.",
            "Heuristic breakout classifications have not demonstrated predictive value.",
            "IEX volume is partial market coverage; prices are raw and unadjusted.",
            "Historical 100-bar context; no intraday monitoring or notifications.",
            "Results are evaluated at the latest available daily bar, not necessarily today's close.",
            "The stage-priority ranking is a research queue, not an expected-return ranking.",
        ],
        "decision": "RESEARCH_ONLY",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
    }
