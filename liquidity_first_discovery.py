"""EDGE Apex v1.5.0 — experimental liquidity-first discovery (read-only).

Snapshot daily volume is a cheap *prefilter*, not proof of 20-day liquidity.
All existing historical price/volume checks remain mandatory.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import math
from collections import Counter

import httpx
from fastapi import APIRouter, HTTPException, Query
from market_data import _credentials, market_universe, bars as fetch_bars
from dynamic_breakout_discovery import (
    symbol_rejection, liquidity_rejection, MIN_PRICE, MIN_AVG_DAILY_VOLUME,
    MIN_BARS,
)
from breakout_intelligence import classify_breakout
from breakout_radar import _rank_key, STAGE_ORDER

router = APIRouter(prefix="/api/breakout", tags=["liquidity-first-discovery"])
VERSION = "1.5.0"
SNAPSHOT_URL = "https://data.alpaca.markets/v2/stocks/snapshots"
MAX_HISTORY_REQUESTS = 24
MAX_SNAPSHOT_SYMBOLS = 120
PAGE_SIZE = 100
PAGE_COUNT = 4
MIN_SNAPSHOT_VOLUME = 50_000  # permissive single-session IEX prefilter
MAX_CONCURRENT = 3


def snapshot_gate(raw: object) -> tuple[float, float] | None:
    """Return (daily volume, price) if snapshot is eligible for further analysis."""
    if not isinstance(raw, dict):
        return None
    daily = raw.get("dailyBar")
    if not isinstance(daily, dict):
        return None
    try:
        price, volume = float(daily["c"]), float(daily["v"])
    except (TypeError, ValueError, KeyError, OverflowError):
        return None
    if not math.isfinite(price) or not math.isfinite(volume):
        return None
    if price < MIN_PRICE or volume < MIN_SNAPSHOT_VOLUME:
        return None
    return volume, price


async def fetch_snapshots(symbols: list[str]) -> dict:
    if not symbols:
        return {}
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            response = await client.get(
                SNAPSHOT_URL,
                headers=_credentials(),
                params={"symbols": ",".join(symbols), "feed": "iex"},
            )
    except httpx.RequestError:
        raise HTTPException(503, "Snapshot prefilter unavailable")
    if response.status_code >= 400:
        raise HTTPException(502, f"Snapshot prefilter request failed ({response.status_code})")
    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(502, "Invalid snapshot response")
    if not isinstance(payload, dict):
        raise HTTPException(502, "Invalid snapshot collection")

    # Alpaca multi-symbol snapshots normally use a top-level symbol map.
    # Also accept a wrapped collection for compatibility with other responses.
    snapshots = payload.get("snapshots", payload)
    if not isinstance(snapshots, dict):
        raise HTTPException(502, "Invalid snapshot collection")

    # Do not mistake a provider error object for a symbol collection.
    if any(key in snapshots for key in ("message", "error", "code")):
        raise HTTPException(502, "Snapshot provider returned an error payload")

    # An empty map is valid: there may be no snapshots for the requested symbols.
    # Reject non-symbol keys rather than silently counting malformed payloads.
    if any(not isinstance(symbol, str) or not isinstance(value, dict)
           for symbol, value in snapshots.items()):
        raise HTTPException(502, "Malformed snapshot entries")
    return {symbol: snapshots[symbol] for symbol in symbols if symbol in snapshots}


@router.get("/discover-liquidity")
async def discover_liquidity(
    limit: int = Query(12, ge=1, le=24),
    offset: int = Query(0, ge=0),
    include_no_setup: bool = Query(False),
    cycle_index: int | None = Query(None, ge=0),
):
    """Two-stage research scan: IEX snapshots first, historical candles second.

    The scheduled cycle rotates its initial alphabetic page and its
    intra-page row window after each directory pass. A single scan is still limited
    to four directory pages, at most 120 IEX snapshots and 24 history calls.
    Existing /discover remains unchanged for comparison and rollback.
    """
    if cycle_index is not None and (type(cycle_index) is not int or cycle_index < 0):
        raise HTTPException(422, "Invalid scan cycle index")
    # An ordinary interactive request keeps its explicit offset. A scheduled
    # scan starts at directory page zero only to discover the current universe
    # size, then rotates its actual sampled origin through all eligible pages.
    first = await market_universe(
        limit=PAGE_SIZE, offset=0 if cycle_index is not None else offset)
    total = first.get("total_eligible")
    if type(total) is not int or total <= 0:
        raise HTTPException(502, "Invalid eligible universe")
    if cycle_index is None and offset >= total:
        raise HTTPException(422, "Offset exceeds eligible universe")
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if cycle_index is not None:
        offset = (cycle_index % total_pages) * PAGE_SIZE
        if offset:
            first = await market_universe(limit=PAGE_SIZE, offset=offset)
    stride = max(1, total_pages // PAGE_COUNT)
    offsets = list(dict.fromkeys([offset] + [
        ((offset // PAGE_SIZE + i * stride) % total_pages) * PAGE_SIZE
        for i in range(1, PAGE_COUNT)
    ]))
    pages = [first]
    for page_offset in offsets[1:]:
        pages.append(await market_universe(limit=PAGE_SIZE, offset=page_offset))

    eligible_pages: list[list[str]] = []
    rejected = Counter()
    records_examined = 0
    seen = set()
    for page in pages:
        assets = page.get("assets")
        if not isinstance(assets, list):
            raise HTTPException(502, "Invalid universe page")
        section = []
        for asset in assets:
            if not isinstance(asset, dict):
                rejected["invalid_asset_record"] += 1
                continue
            symbol = asset.get("symbol")
            if symbol in seen:
                continue
            seen.add(symbol)
            records_examined += 1
            reason = symbol_rejection(asset)
            if reason:
                rejected[reason] += 1
            else:
                section.append(symbol)
        eligible_pages.append(section)

    # Rotate within each sampled page after a full directory pass. Without
    # this, every scan selects the first ~30 symbols in each alphabetic page
    # and never considers the rest, even when the starting page rotates.
    row_shift = (
        ((cycle_index // total_pages) * (MAX_SNAPSHOT_SYMBOLS // PAGE_COUNT)) % PAGE_SIZE
        if cycle_index is not None else 0
    )
    pool = []
    for row in range(max((len(s) for s in eligible_pages), default=0)):
        for section in eligible_pages:
            if row < len(section):
                pool.append(section[(row + row_shift) % len(section)])
            if len(pool) >= MAX_SNAPSHOT_SYMBOLS:
                break
        if len(pool) >= MAX_SNAPSHOT_SYMBOLS:
            break
    if not pool:
        return {"version": VERSION, "status": "no_eligible_symbols", "analyzed_count": 0,
                "candidate_count": 0, "snapshot_symbols_requested": 0,
                "history_requests_attempted": 0, "read_only": True,
                "trading_enabled": False, "autopilot_enabled": False,
                "provider": "alpaca", "historical_feed": "iex",
                "total_eligible": total, "directory_pages_total": total_pages,
                "rotation_cycle": cycle_index, "rotation_start_offset": offset,
                "directory_records_examined": records_examined,
                "sampled_page_offsets": offsets, "analyzed_symbols": [],
                "ranked_candidates": [], "failure_count": 0}

    # Snapshot API supports multiple symbols in one request; use bounded chunks.
    snapshots = {}
    for start in range(0, len(pool), 40):
        snapshots.update(await fetch_snapshots(pool[start:start + 40]))
    eligible = []
    for symbol in pool:
        gate = snapshot_gate(snapshots.get(symbol))
        if gate is None:
            rejected["snapshot_missing_or_below_prefilter"] += 1
        else:
            eligible.append((symbol, gate[0]))
    eligible.sort(key=lambda item: (-item[1], item[0]))

    semaphore = asyncio.Semaphore(MAX_CONCURRENT)
    async def inspect(symbol: str):
        async with semaphore:
            try:
                result = await fetch_bars(symbol=symbol, timeframe="1Day", limit=100, end=None)
                candles = result.get("bars") or []
                reason = liquidity_rejection(candles)
                if reason:
                    return None, reason, None
                assessment = classify_breakout(candles)
                timestamp = dt.datetime.fromisoformat(assessment["as_of"].replace("Z", "+00:00"))
                if timestamp.tzinfo is None:
                    return None, "invalid_timestamp", None
                age = dt.datetime.now(dt.timezone.utc) - timestamp.astimezone(dt.timezone.utc)
                if age < dt.timedelta(0) or age > dt.timedelta(days=7):
                    return None, "stale_or_future_candle", None
                assessment.update({"symbol": symbol, "feed": result.get("feed"),
                                   "adjustment": result.get("adjustment"), "bars_used": len(candles)})
                return assessment, None, None
            except HTTPException as exc:
                return None, None, {"symbol": symbol, "http_status": exc.status_code}
            except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError):
                return None, "invalid_market_data", None

    analyzed, failures, attempts = [], [], 0
    cursor = 0
    while len(analyzed) < limit and cursor < len(eligible) and attempts < MAX_HISTORY_REQUESTS:
        batch_size = min(MAX_CONCURRENT, limit - len(analyzed), MAX_HISTORY_REQUESTS - attempts, len(eligible) - cursor)
        symbols = [s for s, _ in eligible[cursor:cursor + batch_size]]
        cursor += batch_size
        attempts += batch_size
        for result, reason, failure in await asyncio.gather(*(inspect(s) for s in symbols)):
            if result is not None:
                analyzed.append(result)
            if reason:
                rejected[reason] += 1
            if failure:
                failures.append(failure)
    ranked = sorted((x for x in analyzed if include_no_setup or x["stage"] != "no_setup"), key=_rank_key)
    return {
        "version": VERSION, "status": "complete" if len(analyzed) >= limit else "partial",
        "provider": "alpaca", "snapshot_feed": "iex", "historical_feed": "iex",
        "total_eligible": total, "directory_records_examined": records_examined,
        "directory_pages_total": total_pages,
        "rotation_cycle": cycle_index, "rotation_start_offset": offset,
        "rotation_row_shift": row_shift,
        "analyzed_symbols": [x["symbol"] for x in analyzed],
        "sampled_page_offsets": offsets, "snapshot_symbols_requested": len(pool),
        "snapshot_symbols_passing_prefilter": len(eligible),
        "history_requests_attempted": attempts, "history_request_budget": MAX_HISTORY_REQUESTS,
        "target_analyzed_count": limit, "target_reached": len(analyzed) >= limit,
        "analyzed_count": len(analyzed), "candidate_count": sum(x["stage"] != "no_setup" for x in analyzed),
        "stage_counts": {stage: sum(x["stage"] == stage for x in analyzed) for stage in STAGE_ORDER},
        "rejection_reason_counts": dict(rejected), "failure_count": len(failures), "failures": failures,
        "ranked_candidates": ranked,
        "filters": {"minimum_price_usd": MIN_PRICE, "snapshot_minimum_daily_iex_volume": MIN_SNAPSHOT_VOLUME,
                    "historical_minimum_20_day_average_volume": MIN_AVG_DAILY_VOLUME,
                    "minimum_daily_bars": MIN_BARS},
        "limitations": ["IEX snapshot volume covers a partial market and can vary by time of day; the prefilter can exclude liquid stocks.",
                        "Sampling four alphabetic pages is not market-wide coverage.",
                        "Snapshot volume ranking is not a ranking of true consolidated liquidity.",
                        "Signals are experimental and have no established predictive edge."],
        "decision": "RESEARCH_ONLY", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
    }
