"""EDGE Apex v1.4.6: bounded, read-only dynamic breakout discovery.

Uses Alpaca's eligible asset directory and the existing breakout classifier.
This is a research queue, not investment advice or a trading signal.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import re

from fastapi import APIRouter, HTTPException, Query
from breakout_intelligence import classify_breakout
from breakout_radar import _rank_key, STAGE_ORDER
from market_data import market_universe, bars as fetch_bars

router = APIRouter(prefix="/api/breakout", tags=["breakout-discovery"])
VERSION = "1.4.6"
MAX_SCAN = 24
MAX_CONCURRENT = 3


@router.get("/discover")
async def discover_breakouts(
    limit: int = Query(12, ge=1, le=MAX_SCAN),
    offset: int = Query(0, ge=0),
    include_no_setup: bool = Query(False),
):
    """Scan one alphabetical universe page, never imply whole-market coverage."""
    # Call the existing universe function with explicit primitive values rather
    # than FastAPI Query defaults, so its current eligibility rules are reused.
    directory = await market_universe(limit=limit, offset=offset)
    assets = directory.get("assets") or []
    if not isinstance(assets, list):
        raise HTTPException(502, "Invalid market universe response")
    selected = [a["symbol"] for a in assets if isinstance(a, dict)
                and isinstance(a.get("symbol"), str)
                and re.fullmatch(r"[A-Z0-9.-]{1,15}", a["symbol"])]
    semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    async def inspect(symbol: str):
        async with semaphore:
            try:
                data = await fetch_bars(symbol=symbol, timeframe="1Day", limit=100, end=None)
                candles = data.get("bars") or []
                if len(candles) < 75:
                    return None, {"symbol": symbol, "reason": "insufficient_daily_candles"}
                assessment = classify_breakout(candles)
                stamp = dt.datetime.fromisoformat(assessment["as_of"].replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    return None, {"symbol": symbol, "reason": "unverifiable_bar_timestamp"}
                age = dt.datetime.now(dt.timezone.utc) - stamp.astimezone(dt.timezone.utc)
                if age < dt.timedelta(0) or age > dt.timedelta(days=7):
                    return None, {"symbol": symbol, "reason": "stale_or_future_daily_candle"}
                assessment.update({"symbol": symbol, "feed": data.get("feed"),
                                   "adjustment": data.get("adjustment"),
                                   "bars_used": len(candles)})
                return assessment, None
            except HTTPException as exc:
                return None, {"symbol": symbol, "reason": "market_data_unavailable",
                              "http_status": exc.status_code}
            except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError):
                return None, {"symbol": symbol, "reason": "invalid_or_incompatible_market_data"}

    outcomes = await asyncio.gather(*(inspect(s) for s in selected))
    assessed = [a for a, e in outcomes if a is not None]
    failures = [e for a, e in outcomes if e is not None]
    ranked = sorted((a for a in assessed if include_no_setup or a["stage"] != "no_setup"),
                    key=_rank_key)
    return {
        "version": VERSION,
        "status": "complete" if not failures else "partial" if assessed else "unavailable",
        "universe": "alpaca_active_tradable_us_equity_alphabetical",
        "total_eligible": directory.get("total_eligible"),
        "offset": offset,
        "limit": limit,
        "next_offset": directory.get("next_offset"),
        "requested_count": len(assets),
        "selected_count": len(selected),
        "analyzed_count": len(assessed),
        "candidate_count": sum(a["stage"] != "no_setup" for a in assessed),
        "returned_count": len(ranked),
        "stage_counts": {stage: sum(a["stage"] == stage for a in assessed) for stage in STAGE_ORDER},
        "ranked_candidates": ranked,
        "failures": failures,
        "ranking_method": "stage_priority_then_conditions_then_distance_v1",
        "coverage_note": "Only this alphabetical page was scanned; this is not a full-market scan.",
        "limitations": [
            "Heuristic classifications have not demonstrated predictive value.",
            "Alphabetical pages are not ranked by liquidity or market relevance.",
            "IEX is partial-market volume; Alpaca raw prices are unadjusted.",
            "No intraday monitoring, notifications, execution, or persistence.",
            "Latest available daily bar may not be today's completed session.",
        ],
        "decision": "RESEARCH_ONLY", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
    }
