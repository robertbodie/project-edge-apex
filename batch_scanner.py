"""EDGE Apex v0.8B.6 — read-only batch and activity-led discovery.

No orders, database writes, background tasks, or scheduling.
Scores are technical heuristics, not predicted returns.
"""
import asyncio
import datetime as dt
import logging
import math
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
SNAPSHOTS_URL = "https://data.alpaca.markets/v2/stocks/snapshots"
MAX_BATCH = 10


def _headers():
    key = os.getenv("APCA_API_KEY_ID", "")
    secret = os.getenv("APCA_API_SECRET_KEY", "")
    if not key or not secret:
        raise HTTPException(503, "Alpaca credentials missing")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret,
            "Accept": "application/json"}


def _valid_symbol(symbol):
    return (isinstance(symbol, str) and 1 <= len(symbol) <= 32
            and all(ch.isascii() and (ch.isalnum() or ch in '.-') for ch in symbol))


async def _universe(client, headers):
    response = await client.get(ASSETS_URL,
        params={"status": "active", "asset_class": "us_equity"}, headers=headers)
    if response.status_code != 200:
        raise HTTPException(503, "Asset directory unavailable")
    try:
        assets = response.json()
        if not isinstance(assets, list):
            raise ValueError("Not a list")
        return sorted({asset["symbol"].upper() for asset in assets
                       if isinstance(asset, dict)
                       and asset.get("status") == "active"
                       and asset.get("class") == "us_equity"
                       and asset.get("tradable") is True
                       and _valid_symbol(asset.get("symbol"))})
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(502, "Invalid asset directory response")


async def _scan_one(client, symbol, headers, start, end, semaphore):
    async with semaphore:
        try:
            response = await client.get(BARS_URL, params={
                "symbols": symbol, "timeframe": "1Day",
                "start": start.isoformat(), "end": end.isoformat(),
                "limit": 100, "feed": "iex", "adjustment": "raw", "sort": "desc",
            }, headers=headers)
            if response.status_code != 200:
                return {"symbol": symbol, "status": "provider_error",
                        "http_status": response.status_code}
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Invalid provider response")
            raw = payload.get("bars", {}).get(symbol, [])
            if not isinstance(raw, list):
                raise ValueError("Invalid candles")
            candles = sorted((parse_bar(bar) for bar in raw),
                             key=lambda bar: bar["timestamp"])
            if len(candles) < 51:
                return {"symbol": symbol, "status": "insufficient_history",
                        "bars": len(candles)}
            stamps = [dt.datetime.fromisoformat(bar["timestamp"]) for bar in candles]
            if len(set(stamps)) != len(stamps):
                return {"symbol": symbol, "status": "duplicate_candles"}
            latest = stamps[-1]
            if latest > end + dt.timedelta(minutes=5) or end - latest > dt.timedelta(days=7):
                return {"symbol": symbol, "status": "stale_data",
                        "latest_bar": latest.isoformat()}
            indicators = analyze_bars(candles)
            scored = score_opportunities(indicators)
            return {"symbol": symbol, "status": "analyzed",
                    "latest_bar": latest.isoformat(),
                    "latest_close": indicators["latest_close"],
                    "best_strategy": scored["best_strategy"],
                    "best_score": scored["best_score"],
                    "qualified": scored["qualified"],
                    "qualified_strategies": scored["qualified_strategies"],
                    "all_strategies": scored["all_strategies"],
                    "bars_analyzed": len(candles)}
        except (httpx.RequestError, ValueError, TypeError, KeyError, AttributeError) as exc:
            log.warning("Scan failed for %s: %s", symbol, type(exc).__name__)
            return {"symbol": symbol, "status": "analysis_error"}


def _summary(symbols, selected, results, minimum_score, offset=None, next_offset=None):
    analyzed = sorted((r for r in results if r["status"] == "analyzed"),
                      key=lambda r: (-r["best_score"], r["symbol"]))
    qualified = [r for r in analyzed if r["best_score"] >= minimum_score]
    failures = [r for r in results if r["status"] != "analyzed"]
    data = {"version": "0.8B.6", "read_only": True,
            "market": "us_equity", "strategy": "balanced",
            "maximum_share_price": None, "minimum_score": minimum_score,
            "total_eligible": len(symbols), "selected": len(selected),
            "analyzed": len(analyzed), "failed": len(failures),
            "qualified_count": len(qualified), "leaderboard": qualified,
            "all_analyzed": analyzed, "failures": failures,
            "note": "IEX is partial market coverage. Scores are heuristics, not probabilities. No trades or database writes."}
    if offset is not None:
        data.update({"offset": offset, "requested": len(selected), "next_offset": next_offset})
    return data


@router.get("/batch")
async def scan_batch(offset: int = Query(0, ge=0),
                     limit: int = Query(5, ge=1, le=MAX_BATCH),
                     minimum_score: int = Query(80, ge=80, le=100)):
    """Preserved alphabetical batch endpoint."""
    headers = _headers()
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            symbols = await _universe(client, headers)
            selected = symbols[offset:offset + limit]
            end = dt.datetime.now(UTC)
            start = end - dt.timedelta(days=540)
            semaphore = asyncio.Semaphore(3)
            results = await asyncio.gather(*[
                _scan_one(client, symbol, headers, start, end, semaphore)
                for symbol in selected])
    except httpx.RequestError:
        log.exception("Scanner provider unavailable")
        raise HTTPException(503, "Scanner provider unavailable")
    next_offset = offset + len(selected) if offset + len(selected) < len(symbols) else None
    data = _summary(symbols, selected, results, minimum_score, offset, next_offset)
    data["requested"] = limit
    return data


def _snapshot_metrics(snapshot):
    """Conservative IEX activity estimate; no consolidated-volume claim."""
    if not isinstance(snapshot, dict):
        return None
    daily = snapshot.get("dailyBar") or {}
    previous = snapshot.get("prevDailyBar") or {}
    if not isinstance(daily, dict) or not isinstance(previous, dict):
        return None
    try:
        close = float(daily["c"])
        prev_close = float(previous["c"])
        volume = float(daily["v"])
        prev_volume = float(previous["v"])
        if not all(math.isfinite(v) for v in (close, prev_close, volume, prev_volume)):
            return None
        if min(close, prev_close, volume, prev_volume) <= 0:
            return None
        move = (close / prev_close - 1) * 100
        volume_ratio = volume / prev_volume
        # Activity is a candidate-selection metric, NOT the final opportunity score.
        activity = abs(move) * min(volume_ratio, 4.0)
        return {"snapshot_close": round(close, 4),
                "snapshot_move_percent": round(move, 2),
                "snapshot_volume_ratio": round(volume_ratio, 2),
                "activity_score": round(activity, 3)}
    except (KeyError, ValueError, TypeError, ZeroDivisionError):
        return None


@router.get("/discover")
async def discover(
    universe_offset: int = Query(0, ge=0),
    universe_limit: int = Query(100, ge=1, le=200),
    candidates: int = Query(5, ge=1, le=MAX_BATCH),
    minimum_score: int = Query(80, ge=80, le=100),
):
    """Activity-rank a bounded universe slice, then technically analyze leaders.

    This is NOT an exhaustive market-wide scan. Pagination and repeat calls
    are required for more coverage. Snapshots are IEX-only.
    """
    headers = _headers()
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            symbols = await _universe(client, headers)
            page = symbols[universe_offset:universe_offset + universe_limit]
            if not page:
                raise HTTPException(422, "Universe offset is beyond eligible symbols")
            # Alpaca accepts a comma-separated symbols list. Bound each chunk
            # to avoid excessively long URLs and provider-side size limits.
            snapshots = {}
            snapshot_errors = 0
            for index in range(0, len(page), 50):
                chunk = page[index:index + 50]
                response = await client.get(SNAPSHOTS_URL, params={
                    "symbols": ",".join(chunk), "feed": "iex"}, headers=headers)
                if response.status_code != 200:
                    log.warning("Alpaca snapshots HTTP %s", response.status_code)
                    snapshot_errors += 1
                    continue
                payload = response.json()
                if not isinstance(payload, dict):
                    snapshot_errors += 1
                    continue
                # The stock snapshots endpoint returns a symbol-keyed object.
                for symbol in chunk:
                    metrics = _snapshot_metrics(payload.get(symbol))
                    if metrics is not None:
                        snapshots[symbol] = metrics
            ranked_candidates = sorted(snapshots,
                key=lambda symbol: (-snapshots[symbol]["activity_score"], symbol))
            selected = ranked_candidates[:candidates]
            end = dt.datetime.now(UTC)
            start = end - dt.timedelta(days=540)
            semaphore = asyncio.Semaphore(3)
            results = await asyncio.gather(*[
                _scan_one(client, symbol, headers, start, end, semaphore)
                for symbol in selected])
    except httpx.RequestError:
        log.exception("Discovery provider unavailable")
        raise HTTPException(503, "Discovery provider unavailable")
    data = _summary(symbols, selected, results, minimum_score)
    data.update({
        "discovery_method": "iex_snapshot_activity_v1",
        "universe_offset": universe_offset,
        "universe_limit": universe_limit,
        "universe_page_size": len(page),
        "snapshot_coverage": len(snapshots),
        "snapshot_request_failures": snapshot_errors,
        "next_universe_offset": (universe_offset + len(page)
                                 if universe_offset + len(page) < len(symbols) else None),
        "candidates_requested": candidates,
        "candidate_activity": [
            {"symbol": symbol, **snapshots[symbol]} for symbol in selected
        ],
        "coverage_note": (
            "Ranks only this alphabetical universe page using IEX daily snapshots. "
            "IEX volume is partial; snapshot activity is not a reliable market-wide ranking. "
            "An empty page of snapshots is not evidence of no opportunities."
        ),
    })
    return data

