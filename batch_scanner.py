
"""EDGE Apex v0.8B.7 — read-only market discovery with risk labels.

Preserves /batch and /discover. No orders, database writes or scheduling.
Scores are technical heuristics, not probabilities or predicted returns.
"""
import asyncio
import datetime as dt
import logging
import math
import os
import re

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
        eligible = {}
        for asset in assets:
            if (isinstance(asset, dict)
                and asset.get("status") == "active"
                and asset.get("class") == "us_equity"
                and asset.get("tradable") is True
                and _valid_symbol(asset.get("symbol"))):
                symbol = asset["symbol"].upper()
                eligible[symbol] = {
                    "name": str(asset.get("name") or ""),
                    "exchange": asset.get("exchange"),
                    "fractionable": bool(asset.get("fractionable", False)),
                    "shortable": bool(asset.get("shortable", False)),
                }
        return dict(sorted(eligible.items()))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(502, "Invalid asset directory response")


def _risk_profile(symbol, asset, indicators=None, snapshot=None):
    """Conservative descriptive flags, not an investment-risk model."""
    name = (asset or {}).get("name", "")
    upper = name.upper()
    flags = []
    # Name/symbol heuristics can be ambiguous; label as possible, not definitive.
    specialty_patterns = (
        (r"\bWARRANTS?\b|\bWT\b", "possible_warrant"),
        (r"\bPREFERRED\b|\bPREFERENCE\b|\bPREF\b", "possible_preferred_share"),
        (r"\bRIGHTS?\b", "possible_right"),
        (r"\bUNITS?\b", "possible_unit"),
    )
    for pattern, flag in specialty_patterns:
        if re.search(pattern, upper):
            flags.append(flag)
    if re.search(r"\.PR[A-Z]?\b|\.P[A-Z]{1,3}\b", symbol.upper()):
        if "possible_preferred_share" not in flags:
            flags.append("possible_preferred_share")
    specialty = bool(flags)

    close = None
    if indicators:
        close = indicators.get("latest_close")
    if close is None and snapshot:
        close = snapshot.get("snapshot_close")
    try:
        close = float(close)
        if not math.isfinite(close) or close <= 0:
            close = None
    except (ValueError, TypeError):
        close = None

    if close is not None and close < 5:
        flags.append("price_below_5")
    if indicators:
        try:
            atr_pct = float(indicators.get("atr_percent"))
            if math.isfinite(atr_pct) and atr_pct >= 8:
                flags.append("high_atr_volatility")
        except (ValueError, TypeError):
            pass
    if snapshot:
        try:
            move = float(snapshot.get("snapshot_move_percent"))
            if math.isfinite(move) and abs(move) >= 15:
                flags.append("large_daily_move")
        except (ValueError, TypeError):
            pass

    # No consolidated dollar volume or spread data: don't assert liquidity quality.
    if specialty:
        category = "specialty"
    elif any(flag in flags for flag in
             ("price_below_5", "high_atr_volatility", "large_daily_move")):
        category = "speculative"
    else:
        category = "standard"
    return {
        "risk_category": category,
        "risk_flags": flags,
        "risk_assessment": "provisional",
        "liquidity_verified": False,
        "spread_verified": False,
        "risk_note": "Classification is heuristic; IEX-only data cannot establish full-market liquidity or spread quality.",
    }


async def _scan_one(client, symbol, headers, start, end, semaphore,
                    asset=None, snapshot=None):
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
            return {
                "symbol": symbol, "status": "analyzed",
                "latest_bar": latest.isoformat(),
                "latest_close": indicators["latest_close"],
                "best_strategy": scored["best_strategy"],
                "best_score": scored["best_score"],
                "qualified": scored["qualified"],
                "qualified_strategies": scored["qualified_strategies"],
                "all_strategies": scored["all_strategies"],
                "bars_analyzed": len(candles),
                "asset_name": (asset or {}).get("name", ""),
                "exchange": (asset or {}).get("exchange"),
                **_risk_profile(symbol, asset, indicators, snapshot),
            }
        except (httpx.RequestError, ValueError, TypeError, KeyError, AttributeError) as exc:
            log.warning("Scan failed for %s: %s", symbol, type(exc).__name__)
            return {"symbol": symbol, "status": "analysis_error"}


def _summary(symbols, selected, results, minimum_score, offset=None, next_offset=None):
    analyzed = sorted((r for r in results if r["status"] == "analyzed"),
                      key=lambda r: (-r["best_score"], r["symbol"]))
    qualified = [r for r in analyzed if r["best_score"] >= minimum_score]
    failures = [r for r in results if r["status"] != "analyzed"]
    data = {
        "version": "0.8B.7", "read_only": True,
        "market": "us_equity", "strategy": "balanced",
        "maximum_share_price": None, "minimum_score": minimum_score,
        "total_eligible": len(symbols), "selected": len(selected),
        "analyzed": len(analyzed), "failed": len(failures),
        "qualified_count": len(qualified), "leaderboard": qualified,
        "all_analyzed": analyzed, "failures": failures,
        "risk_categories": ["standard", "speculative", "specialty"],
        "note": "IEX partial coverage. Scores are heuristics, not probabilities. Risk categories are provisional. No trades or database writes.",
    }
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
            assets = await _universe(client, headers)
            symbols = list(assets)
            selected = symbols[offset:offset + limit]
            end = dt.datetime.now(UTC)
            start = end - dt.timedelta(days=540)
            semaphore = asyncio.Semaphore(3)
            results = await asyncio.gather(*[
                _scan_one(client, symbol, headers, start, end, semaphore,
                          asset=assets[symbol]) for symbol in selected])
    except httpx.RequestError:
        log.exception("Scanner provider unavailable")
        raise HTTPException(503, "Scanner provider unavailable")
    next_offset = offset + len(selected) if offset + len(selected) < len(symbols) else None
    data = _summary(symbols, selected, results, minimum_score, offset, next_offset)
    data["requested"] = limit
    return data


def _snapshot_metrics(snapshot):
    """Conservative IEX activity estimate, not consolidated-market volume."""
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
    """Activity-rank a bounded alphabetical slice; not an exhaustive scan."""
    headers = _headers()
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            assets = await _universe(client, headers)
            symbols = list(assets)
            page = symbols[universe_offset:universe_offset + universe_limit]
            if not page:
                raise HTTPException(422, "Universe offset is beyond eligible symbols")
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
                try:
                    payload = response.json()
                except ValueError:
                    snapshot_errors += 1
                    continue
                if not isinstance(payload, dict):
                    snapshot_errors += 1
                    continue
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
                _scan_one(client, symbol, headers, start, end, semaphore,
                          asset=assets[symbol], snapshot=snapshots[symbol])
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
            {"symbol": symbol, **snapshots[symbol],
             **_risk_profile(symbol, assets[symbol], snapshot=snapshots[symbol])}
            for symbol in selected
        ],
        "coverage_note": (
            "Ranks only this alphabetical universe page using IEX daily snapshots. "
            "IEX volume is partial; activity is not a reliable market-wide ranking. "
            "No snapshot coverage is not evidence of no opportunities."
        ),
    })
    return data
