"""EDGE Apex v1.4.8: stratified bounded read-only stock discovery with quality filters.

Heuristic research only; no orders, persistence, or predictive-performance claims.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import math
import re
from fastapi import APIRouter, HTTPException, Query
from breakout_intelligence import classify_breakout
from breakout_radar import _rank_key, STAGE_ORDER
from market_data import market_universe, bars as fetch_bars

router = APIRouter(prefix="/api/breakout", tags=["breakout-discovery"])
VERSION = "1.4.8"
MAX_SCAN = 24
MAX_CONCURRENT = 3
PAGE_SIZE = 100
MAX_DIRECTORY_PAGES = 4
MIN_PRICE = 5.0
MIN_AVG_DAILY_VOLUME = 200_000
MIN_BARS = 75

# Conservative common-stock/ETF ticker shape. This is a screening shortcut,
# not a guarantee that a security is a conventional common share.
STANDARD_SYMBOL = re.compile(r"[A-Z]{1,5}(?:\.[A-Z])?")
EXCLUDED_NAME_TERMS = re.compile(
    r"\b(?:warrants?|rights?|units?|preferred|depositary shares?|notes?|debentures?)\b",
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
    limit: int = Query(12, ge=1, le=MAX_SCAN),
    offset: int = Query(0, ge=0),
    include_no_setup: bool = Query(False),
):
    """Sample up to four separated alphabetical pages; inspect at most `limit` symbols.

    offset selects the starting alphabetical page. Other pages are spaced
    deterministically through the remaining directory; not liquidity ranked.
    """
    first = await market_universe(limit=PAGE_SIZE, offset=offset)
    total = first.get("total_eligible")
    if not isinstance(total, int) or total < 0:
        raise HTTPException(502, "Invalid universe size")
    if offset >= total and total:
        raise HTTPException(422, "Offset exceeds eligible universe")
    # The underlying universe function refetches Alpaca's full directory per
    # page. Limit directory requests to four to avoid expensive repeated calls.
    available_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page_count = min(MAX_DIRECTORY_PAGES, available_pages)
    first_page = offset // PAGE_SIZE
    stride = max(1, available_pages // page_count)
    page_numbers = [(first_page + i * stride) % available_pages for i in range(page_count)]
    page_offsets = list(dict.fromkeys([offset] + [n * PAGE_SIZE for n in page_numbers[1:]]))
    directory_pages = [first]
    for page_offset in page_offsets[1:]:
        directory_pages.append(await market_universe(limit=PAGE_SIZE, offset=page_offset))

    rejected = []
    eligible_by_page = []
    records_examined = 0
    for page in directory_pages:
        assets = page.get("assets")
        if not isinstance(assets, list):
            raise HTTPException(502, "Invalid market universe response")
        records_examined += len(assets)
        eligible = []
        for asset in assets:
            if not isinstance(asset, dict):
                rejected.append({"symbol": None, "reason": "invalid_asset_record"})
                continue
            reason = symbol_rejection(asset)
            if reason:
                rejected.append({"symbol": asset.get("symbol"), "reason": reason})
            else:
                eligible.append(asset["symbol"])
        eligible_by_page.append(eligible)

    # Round-robin across sampled directory sections, avoiding repeated symbols.
    selected = []
    seen = set()
    positions = [0] * len(eligible_by_page)
    while len(selected) < limit:
        progressed = False
        for i, candidates in enumerate(eligible_by_page):
            if positions[i] >= len(candidates):
                continue
            symbol = candidates[positions[i]]
            positions[i] += 1
            progressed = True
            if symbol not in seen:
                seen.add(symbol)
                selected.append(symbol)
            if len(selected) >= limit:
                break
        if not progressed:
            break
    eligible_unselected = sum(map(len, eligible_by_page)) - len(selected)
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
                assessment.update({"symbol": symbol, "feed": data.get("feed"),
                                   "adjustment": data.get("adjustment"), "bars_used": len(candles),
                                   "average_daily_volume_20": round(sum(float(c["volume"]) for c in candles[-20:]) / 20),
                                   "minimum_price": MIN_PRICE})
                return assessment, None, None
            except HTTPException as exc:
                return None, None, {"symbol": symbol, "reason": "market_data_unavailable", "http_status": exc.status_code}
            except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError):
                return None, None, {"symbol": symbol, "reason": "invalid_or_incompatible_market_data"}

    outcomes = await asyncio.gather(*(inspect(s) for s in selected))
    assessed = [a for a, _, _ in outcomes if a is not None]
    rejected += [r for _, r, _ in outcomes if r is not None]
    failures = [f for _, _, f in outcomes if f is not None]
    ranked = sorted((a for a in assessed if include_no_setup or a["stage"] != "no_setup"), key=_rank_key)
    total = directory.get("total_eligible")
    return {
        "version": VERSION,
        "status": "complete" if not failures else "partial" if assessed else "unavailable",
        "universe": "alpaca_active_tradable_us_equity_alphabetical_filtered",
        "total_eligible": total,
        "offset": offset,
        "limit": limit,
        "universe_page_size": PAGE_SIZE,
        "directory_pages_sampled": len(directory_pages),
        "sampled_page_offsets": page_offsets,
        "eligible_not_selected_count": eligible_unselected,
        "directory_records_unexamined_estimate": max(0, total - records_examined),
        "next_offset": directory.get("next_offset"),
        "directory_records_examined": records_examined,
        "selected_count": len(selected),
        "analyzed_count": len(assessed),
        "rejected_count": len(rejected),
        "rejected": rejected,
        "failure_count": len(failures),
        "failures": failures,
        "candidate_count": sum(a["stage"] != "no_setup" for a in assessed),
        "returned_count": len(ranked),
        "stage_counts": {stage: sum(a["stage"] == stage for a in assessed) for stage in STAGE_ORDER},
        "ranked_candidates": ranked,
        "filters": {"minimum_price_usd": MIN_PRICE, "minimum_20_day_average_volume": MIN_AVG_DAILY_VOLUME,
                    "minimum_daily_bars": MIN_BARS, "max_market_data_requests": MAX_SCAN, "max_directory_pages": MAX_DIRECTORY_PAGES},
        "ranking_method": "stage_priority_then_conditions_then_distance_v1",
        "coverage_note": "Up to four separated alphabetical pages sampled; round-robin selection, at most limit market-data requests. Not a full-market or liquidity-ranked scan.",
        "limitations": [
            "Heuristic classifications have not demonstrated predictive value.",
            "Stratified alphabetical sampling can still miss liquid stocks; the ticker/name filter is imperfect.",
            "IEX volume is partial-market; volume thresholds are feed-dependent.",
            "Raw unadjusted prices may contain corporate-action distortions.",
            "No intraday monitoring, notifications, execution, or persistence.",
        ],
        "decision": "RESEARCH_ONLY", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
    }
