"""Sentinel broad rolling-universe prefilter + bounded evidence-first research.

ONE Alpaca eligible-asset-directory fetch, then a rotating sample of up to
400 symbols, cheap IEX daily snapshots, ranked by transparent *heuristics*,
and at most 24 historical requests / 12 complete technical analyses.
Only the subsequent top technical candidates receive SEC, news, insider
and Groq enrichment in sentinel_stocks. No broker orders or prediction.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import HTTPException

from market_data import ASSETS_URL, _credentials, bars as fetch_bars
from liquidity_first_discovery import fetch_snapshots, snapshot_gate
from dynamic_breakout_discovery import (
    liquidity_rejection, symbol_rejection, MIN_PRICE, MIN_AVG_DAILY_VOLUME,
    MIN_BARS,
)
from breakout_intelligence import classify_breakout
from breakout_radar import _rank_key, STAGE_ORDER

log = logging.getLogger("edge-apex.broad-market")
VERSION = "1.6.0"
BROAD_SYMBOLS_PER_RUN = 400
SNAPSHOT_CHUNK = 40
SNAPSHOT_CONCURRENCY = 3
MAX_HISTORY_REQUESTS = 24
TARGET_TECHNICAL_ANALYSES = 12
HISTORY_CONCURRENCY = 3
DAILY_BAR_MAX_AGE = timedelta(days=7)
SYMBOL = re.compile(r"^[A-Z]{1,5}(?:\.[A-Z])?$")


async def fetch_full_eligible_symbols():
    """One bulk asset-list request; filters untradeable/nonstandard securities.

    Universe does NOT prove Alpaca has data for every symbol. The IEX
    provider entitlement determines which snapshots and candles are visible.
    """
    try:
        async with httpx.AsyncClient(timeout=28.0, follow_redirects=False) as client:
            response = await client.get(ASSETS_URL, headers=_credentials(),
                                        params={"status": "active", "asset_class": "us_equity"})
        response.raise_for_status()
        assets = response.json()
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        raise HTTPException(503, "Alpaca eligible stock directory unavailable") from exc
    if not isinstance(assets, list):
        raise HTTPException(502, "Invalid Alpaca asset directory")
    symbols = set()
    for asset in assets:
        if (not isinstance(asset, dict) or asset.get("class") != "us_equity"
                or asset.get("status") != "active" or asset.get("tradable") is not True):
            continue
        symbol = asset.get("symbol")
        if symbol_rejection(asset) is not None:
            continue
        if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
            continue
        symbols.add(symbol)
    if not symbols:
        raise HTTPException(503, "No eligible stock symbols in Alpaca asset directory")
    return sorted(symbols)


def rolling_window(symbols, cycle_index, *, window_size=BROAD_SYMBOLS_PER_RUN):
    if (type(cycle_index) is not int or cycle_index < 0 or not isinstance(symbols, list)
            or not symbols or type(window_size) is not int or not 1 <= window_size <= 500):
        raise ValueError("Invalid broad screening window")
    # Contiguous window ensures every stable-universe symbol is included in
    # a cycle of ceil(n/window_size) scheduled attempts, including remainders.
    n = len(symbols)
    groups = (n + window_size - 1)//window_size
    start = (cycle_index % groups)*window_size
    selected = symbols[start:min(n, start+window_size)]
    return start, selected, groups


def _number(value, *, strictly_positive=False):
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(v) or (v <= 0 if strictly_positive else v < 0):
        return None
    return v


def snapshot_priority(symbol, raw, *, now=None):
    """Rank *observations*, not forecast gains or risk-adjusted returns."""
    now = now or datetime.now(timezone.utc)
    gate = snapshot_gate(raw)
    if not SYMBOL.fullmatch(symbol) or gate is None:
        return None
    daily = raw.get("dailyBar")
    stamp = daily.get("t")
    if not isinstance(stamp, str):
        return None
    try:
        dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if dt.tzinfo is None:
        return None
    age = now - dt.astimezone(timezone.utc)
    if age < timedelta(minutes=-5) or age > DAILY_BAR_MAX_AGE:
        return None
    volume, price = gate
    prev = raw.get("prevDailyBar") if isinstance(raw.get("prevDailyBar"), dict) else {}
    previous_close = _number(prev.get("c"), strictly_positive=True)
    previous_volume = _number(prev.get("v"), strictly_positive=True)
    change = 100 * (price / previous_close - 1) if previous_close else None
    relative = volume / previous_volume if previous_volume else None
    dollar_proxy = volume * price
    # Capped components prevent a very large/volatile stock monopolizing
    # the queue; unknown previous-day data never become invented zeros.
    movement_points = min(abs(change), 12)*2 if change is not None else 0
    relative_points = min(relative, 3.0)*10 if relative is not None else 0
    turnover_points = max(0, min(10, math.log10(max(dollar_proxy, 1))))*4
    points = round(movement_points+relative_points+turnover_points, 2)
    return {
        "symbol":symbol,
        "priority_points":points,
        "priority_kind":"heuristic_research_queue_not_win_probability",
        "price_reference":round(price, 4),
        "daily_iex_volume":int(volume),
        "dollar_volume_proxy":round(dollar_proxy, 2),
        "change_vs_prior_close_pct":round(change, 3) if change is not None else None,
        "daily_iex_volume_ratio":round(relative, 3) if relative is not None else None,
        "snapshot_bar_at":dt.astimezone(timezone.utc).isoformat(),
        "snapshot_age_hours":round(age.total_seconds()/3600, 2),
    }


async def broad_priority_discovery(*, cycle_index, universe_reader=None,
                                   snapshots_reader=None, bars_reader=None,
                                   now=None, target=TARGET_TECHNICAL_ANALYSES):
    """Read-only staged discovery with visible provider and sampling limits."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or type(cycle_index) is not int or cycle_index < 0:
        raise ValueError("Invalid timezone or scan cycle")
    if type(target) is not int or not 1 <= target <= TARGET_TECHNICAL_ANALYSES:
        raise ValueError("Invalid deep analysis target")

    universe = await (universe_reader or fetch_full_eligible_symbols)()
    if not isinstance(universe, list) or not universe or universe != sorted(set(universe)):
        raise ValueError("Invalid or unsorted eligible market universe")
    if any(not isinstance(x, str) or not SYMBOL.fullmatch(x) for x in universe):
        raise ValueError("Invalid symbol in directory")
    start, selected, groups = rolling_window(universe, cycle_index)
    request_batches = [selected[i:i+SNAPSHOT_CHUNK]
                       for i in range(0, len(selected), SNAPSHOT_CHUNK)]
    sem = asyncio.Semaphore(SNAPSHOT_CONCURRENCY)
    reader = snapshots_reader or fetch_snapshots

    async def fetch_batch(chunk):
        async with sem:
            try:
                results = await reader(chunk)
                if not isinstance(results, dict):
                    raise ValueError("Malformed snapshot response")
                if any(s not in chunk for s in results):
                    raise ValueError("Unrequested symbol in snapshot response")
                return results, None
            except (HTTPException, httpx.HTTPError, ValueError, TypeError) as exc:
                log.warning("Alpaca snapshot chunk unavailable: %s", type(exc).__name__)
                return {}, "snapshot_chunk_unavailable"

    responses = await asyncio.gather(*(fetch_batch(chunk) for chunk in request_batches))
    failures = sum(err is not None for _,err in responses)
    snapshots = {}
    for result, _ in responses:
        snapshots.update(result)
    if not snapshots:
        raise HTTPException(503, "No usable Alpaca snapshot coverage for scheduled scan")
    selected_set = set(selected)
    observed = [s for s in selected if s in snapshots]
    scored = []
    rejected = Counter()
    for sym in observed:
        item = snapshot_priority(sym, snapshots[sym], now=now)
        if item is None:
            rejected["stale_invalid_or_below_prefilter"] += 1
        else:
            scored.append(item)
    # Score follows observed price moves, relative IEX volume and dollar
    # volume. It is NOT an estimate of a future gain or model confidence.
    scored.sort(key=lambda r: (-r["priority_points"], r["symbol"]))
    reader_bars = bars_reader or fetch_bars
    history_sem = asyncio.Semaphore(HISTORY_CONCURRENCY)

    async def inspect(priority):
        symbol = priority["symbol"]
        async with history_sem:
            try:
                response = await reader_bars(
                    symbol=symbol, timeframe="1Day", limit=100, end=None)
                candles = response.get("bars")
                if not isinstance(candles, list):
                    raise ValueError("No valid historical candles")
                reason = liquidity_rejection(candles)
                if reason:
                    return None, reason, None
                assessment = classify_breakout(candles)
                stamp = datetime.fromisoformat(
                    assessment["as_of"].replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    raise ValueError("Historical bar lacks timezone")
                age = now - stamp.astimezone(timezone.utc)
                if age < timedelta(minutes=-5) or age > DAILY_BAR_MAX_AGE:
                    return None, "stale_or_future_historical_bar", None
                assessment.update({
                    "symbol":symbol,
                    "feed":response.get("feed"),
                    "adjustment":response.get("adjustment"),
                    "bars_used":len(candles),
                    "prefilter_priority":priority,
                })
                return assessment, None, None
            except HTTPException as exc:
                return None,None,{"symbol":symbol, "http_status":exc.status_code}
            except (TypeError,ValueError,KeyError,OverflowError,ZeroDivisionError):
                return None,"invalid_market_data",None

    valid, history_failures, attempts = [], [], 0
    cursor = 0
    while (len(valid) < target and attempts < MAX_HISTORY_REQUESTS
           and cursor < len(scored)):
        batch_count = min(
            HISTORY_CONCURRENCY,
            target-len(valid),
            MAX_HISTORY_REQUESTS-attempts,
            len(scored)-cursor,
        )
        group = scored[cursor:cursor+batch_count]
        cursor += batch_count
        attempts += batch_count
        for result, reason, error in await asyncio.gather(
                *(inspect(x) for x in group)):
            if result is not None:
                valid.append(result)
            elif reason:
                rejected[reason] += 1
            if error:
                history_failures.append(error)

    ranked = sorted(
        (x for x in valid if x.get("stage") != "no_setup"), key=_rank_key)
    # Original page offset is a position in the *eligible* sorted market
    # directory, not the raw Alpaca directory; avoid misleading claims.
    page_offsets = sorted({
        ((start+i) // 100)*100 for i in range(len(selected))
    })
    status = ("complete" if len(valid) >= target and failures == 0
              else "partial")
    return {
        "version":VERSION,
        "status":status, "provider":"alpaca",
        "snapshot_feed":"iex", "historical_feed":"iex",
        "total_eligible":len(universe),
        "directory_pages_total":math.ceil(len(universe)/100),
        "rotation_cycle":cycle_index,
        "rotation_start_offset":start,
        "rotation_group_count":groups,
        "sampled_page_offsets":page_offsets,
        "directory_records_examined":len(universe),
        "snapshot_symbols_requested":len(selected),
        "snapshot_symbols_received":len(observed),
        "snapshot_symbols_observed":observed,
        "snapshot_valid_prefilter_count":len(scored),
        "snapshot_valid_prefilter_symbols":[x["symbol"] for x in scored],
        "snapshot_symbols_passing_prefilter":len(scored),
        "snapshot_batch_failures":failures,
        "snapshot_batches_attempted":len(request_batches),
        "history_requests_attempted":attempts,
        "history_request_budget":MAX_HISTORY_REQUESTS,
        "target_analyzed_count":target,
        "target_reached":len(valid)>=target,
        "analyzed_count":len(valid),
        "analyzed_symbols":[x["symbol"] for x in valid],
        "candidate_count":len(ranked),
        "stage_counts":{s:sum(x["stage"]==s for x in valid)
                        for s in STAGE_ORDER},
        "rejection_reason_counts":dict(rejected),
        "failure_count":failures+len(history_failures),
        "failures":history_failures[:24],
        "ranked_candidates":ranked,
        "prefilter_top":[
            {"symbol":x["symbol"], "priority_points":x["priority_points"],
             "snapshot_bar_at":x["snapshot_bar_at"]}
            for x in scored[:10]
        ],
        "filters":{
            "minimum_price_usd":MIN_PRICE,
            "minimum_iex_daily_volume":50000,
            "historical_minimum_20_day_average_volume":MIN_AVG_DAILY_VOLUME,
            "minimum_daily_bars":MIN_BARS,
        },
        "limitations":[
            "Market directory is discovered on each scan, but only one rotating "
            "window of up to 400 symbols has snapshot requests per 15-minute run.",
            "Alpaca IEX snapshots provide partial exchange visibility, not "
            "consolidated stock liquidity or live executable quotes.",
            "Snapshot priority is a capped heuristic, not a win probability, "
            "forecast, catalyst confirmation or investment recommendation.",
            "A maximum of 24 historical requests is attempted, yielding up "
            "to 12 full technical analyses; enrichment is limited to top results.",
        ],
        "research_only":True,
        "decision":"RESEARCH_ONLY",
        "trading_enabled":False,
        "autopilot_enabled":False,
    }
