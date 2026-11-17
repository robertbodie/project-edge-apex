"""EDGE Apex v1.4.9 — bounded, replacement-aware breakout discovery.

Read-only research. No trading, orders, or predictive claims.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import math
import re
from collections import Counter

from fastapi import APIRouter, HTTPException, Query
from breakout_intelligence import classify_breakout
from breakout_radar import _rank_key, STAGE_ORDER
from market_data import market_universe, bars as fetch_bars

router = APIRouter(prefix="/api/breakout", tags=["breakout-discovery"])
VERSION = "1.4.9"
MAX_TARGET = 24
MAX_REQUESTS = 24
MAX_CONCURRENT = 3
PAGE_SIZE = 100
MAX_DIRECTORY_PAGES = 4
MIN_PRICE = 5.0
MIN_AVG_DAILY_VOLUME = 200_000
MIN_BARS = 75
STANDARD_SYMBOL = re.compile(r"[A-Z]{1,5}(?:\.[A-Z])?")
# Reject explicit security types, not incidental words within company names.
EXCLUDED_NAME_TERMS = re.compile(
    r"\b(?:warrants?|rights?|preferred\s+(?:stock|shares?)|"
    r"depositary\s+shares?|senior\s+notes?|subordinated\s+notes?|"
    r"debentures?)\b",
    re.IGNORECASE,
)


def symbol_rejection(asset: dict) -> str | None:
    symbol = asset.get("symbol")
    name = asset.get("name") or ""
    if not isinstance(symbol, str) or not STANDARD_SYMBOL.fullmatch(symbol) or symbol.endswith((".U", ".W", ".R")):
        return "nonstandard_symbol"
    if not isinstance(name, str) or EXCLUDED_NAME_TERMS.search(name):
        return "nonstandard_security_name"
    return None


def liquidity_rejection(candles: list[dict]) -> str | None:
    if len(candles) < MIN_BARS:
        return "insufficient_daily_candles"
    try:
        close = float(candles[-1]["close"])
        volumes = [float(c["volume"]) for c in candles[-20:]]
        if not math.isfinite(close) or any(not math.isfinite(v) or v < 0 for v in volumes):
            return "invalid_price_or_volume"
        if close < MIN_PRICE:
            return "below_minimum_price"
        if sum(volumes) / len(volumes) < MIN_AVG_DAILY_VOLUME:
            return "below_minimum_average_volume"
    except (KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
        return "invalid_price_or_volume"
    return None


@router.get("/discover")
async def discover_breakouts(
    limit: int = Query(12, ge=1, le=MAX_TARGET),
    offset: int = Query(0, ge=0),
    include_no_setup: bool = Query(False),
):
    """Try replacement symbols until `limit` usable assessments or 24 data requests.

    Sampling is stratified across at most four alphabetic directory pages;
    it is not a full-market or liquidity-ranked scan.
    """
    first = await market_universe(limit=PAGE_SIZE, offset=offset)
    total = first.get("total_eligible")
    if not isinstance(total, int) or total < 0:
        raise HTTPException(502, "Invalid universe size")
    if offset >= total and total:
        raise HTTPException(422, "Offset exceeds eligible universe")

    available_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page_count = min(MAX_DIRECTORY_PAGES, available_pages)
    first_page = offset // PAGE_SIZE
    stride = max(1, available_pages // page_count)
    page_numbers = [(first_page + i * stride) % available_pages for i in range(page_count)]
    page_offsets = list(dict.fromkeys([offset] + [n * PAGE_SIZE for n in page_numbers[1:]]))
    directory_pages = [first]
    for page_offset in page_offsets[1:]:
        directory_pages.append(await market_universe(limit=PAGE_SIZE, offset=page_offset))

    directory_rejected = []
    eligible_by_page = []
    records_examined = 0
    seen_directory = set()
    for page in directory_pages:
        assets = page.get("assets")
        if not isinstance(assets, list):
            raise HTTPException(502, "Invalid market universe response")
        for asset in assets:
            if not isinstance(asset, dict):
                directory_rejected.append({"symbol": None, "reason": "invalid_asset_record"})
                records_examined += 1
                continue
            symbol = asset.get("symbol")
            if symbol in seen_directory:
                continue
            seen_directory.add(symbol)
            records_examined += 1
        candidates = []
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            reason = symbol_rejection(asset)
            if reason:
                if asset.get("symbol") in seen_directory:
                    directory_rejected.append({"symbol": asset.get("symbol"), "reason": reason})
            else:
                candidates.append(asset["symbol"])
        eligible_by_page.append(candidates)

    # Round-robin ordering keeps replacements spread across sampled sections.
    pool = []
    seen = set()
    positions = [0] * len(eligible_by_page)
    while True:
        progressed = False
        for i, candidates in enumerate(eligible_by_page):
            if positions[i] >= len(candidates):
                continue
            symbol = candidates[positions[i]]
            positions[i] += 1
            progressed = True
            if symbol not in seen:
                seen.add(symbol)
                pool.append(symbol)
        if not progressed:
            break

    semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    async def inspect(symbol: str):
        async with semaphore:
            try:
                data = await fetch_bars(symbol=symbol, timeframe="1Day", limit=100, end=None)
                candles = data.get("bars") or []
                reason = liquidity_rejection(candles)
                if reason:
                    return None, {"symbol": symbol, "reason": reason}, None
                assessment = classify_breakout(candles)
                stamp = dt.datetime.fromisoformat(assessment["as_of"].replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    return None, {"symbol": symbol, "reason": "unverifiable_bar_timestamp"}, None
                age = dt.datetime.now(dt.timezone.utc) - stamp.astimezone(dt.timezone.utc)
                if age < dt.timedelta(0) or age > dt.timedelta(days=7):
                    return None, {"symbol": symbol, "reason": "stale_or_future_daily_candle"}, None
                assessment.update({
                    "symbol": symbol, "feed": data.get("feed"),
                    "adjustment": data.get("adjustment"), "bars_used": len(candles),
                    "average_daily_volume_20": round(sum(float(c["volume"]) for c in candles[-20:]) / 20),
                    "minimum_price": MIN_PRICE,
                })
                return assessment, None, None
            except HTTPException as exc:
                return None, None, {"symbol": symbol, "reason": "market_data_unavailable", "http_status": exc.status_code}
            except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError):
                return None, None, {"symbol": symbol, "reason": "invalid_or_incompatible_market_data"}

    assessed = []
    data_rejected = []
    failures = []
    attempted = []
    # Only schedule as many as needed per batch; do not exceed the data-request budget.
    cursor = 0
    while len(assessed) < limit and cursor < len(pool) and len(attempted) < MAX_REQUESTS:
        remaining_target = limit - len(assessed)
        remaining_budget = MAX_REQUESTS - len(attempted)
        batch_size = min(MAX_CONCURRENT, remaining_target, remaining_budget, len(pool) - cursor)
        batch = pool[cursor:cursor + batch_size]
        cursor += batch_size
        attempted.extend(batch)
        outcomes = await asyncio.gather(*(inspect(s) for s in batch))
        for assessment, rejection, failure in outcomes:
            if assessment is not None:
                assessed.append(assessment)
            if rejection is not None:
                data_rejected.append(rejection)
            if failure is not None:
                failures.append(failure)

    rejected = directory_rejected + data_rejected
    ranked = sorted(
        (a for a in assessed if include_no_setup or a["stage"] != "no_setup"),
        key=_rank_key,
    )
    return {
        "version": VERSION,
        "status": "complete" if len(assessed) >= limit else "partial" if assessed else "unavailable",
        "universe": "alpaca_active_tradable_us_equity_stratified_filtered",
        "total_eligible": total,
        "offset": offset,
        "limit": limit,
        "universe_page_size": PAGE_SIZE,
        "directory_pages_sampled": len(directory_pages),
        "sampled_page_offsets": page_offsets,
        "directory_records_examined": records_examined,
        "directory_records_unexamined_estimate": max(0, total - records_examined),
        "directory_eligible_pool_count": len(pool),
        "eligible_not_selected_count": len(pool) - len(attempted),
        "next_offset": first.get("next_offset"),
        "selected_count": len(attempted),
        "market_data_requests_attempted": len(attempted),
        "market_data_request_budget": MAX_REQUESTS,
        "replacement_attempts": max(0, len(attempted) - limit),
        "target_analyzed_count": limit,
        "target_reached": len(assessed) >= limit,
        "analyzed_count": len(assessed),
        "rejected_count": len(rejected),
        "directory_rejected_count": len(directory_rejected),
        "market_data_rejected_count": len(data_rejected),
        "rejection_reason_counts": dict(Counter(r["reason"] for r in rejected)),
        "rejected": rejected,
        "failure_count": len(failures),
        "failures": failures,
        "candidate_count": sum(a["stage"] != "no_setup" for a in assessed),
        "returned_count": len(ranked),
        "stage_counts": {stage: sum(a["stage"] == stage for a in assessed) for stage in STAGE_ORDER},
        "ranked_candidates": ranked,
        "filters": {
            "minimum_price_usd": MIN_PRICE,
            "minimum_20_day_average_volume": MIN_AVG_DAILY_VOLUME,
            "minimum_daily_bars": MIN_BARS,
            "max_market_data_requests": MAX_REQUESTS,
            "max_directory_pages": MAX_DIRECTORY_PAGES,
        },
        "ranking_method": "stage_priority_then_conditions_then_distance_v1",
        "coverage_note": "Up to four separated alphabetical pages; replacements attempted until target analyzed or 24 market-data requests. Not full-market or liquidity-ranked.",
        "limitations": [
            "Heuristic classifications have not demonstrated predictive value.",
            "Stratified alphabetical sampling can miss liquid stocks; name and ticker filters are imperfect.",
            "IEX volume is partial-market and volume thresholds are feed-dependent.",
            "Raw unadjusted prices may contain corporate-action distortions.",
            "No intraday monitoring, notifications, execution, or persistence.",
        ],
        "decision": "RESEARCH_ONLY", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
    }
