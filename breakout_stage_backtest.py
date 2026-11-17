"""EDGE Apex v1.5.1: point-in-time breakout-stage historical study.

Research only. Uses completed daily bars, no trades or forecasting claims.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from collections import defaultdict
from statistics import mean, median

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from breakout_intelligence import classify_breakout
from market_data import bars as fetch_bars

router = APIRouter(prefix="/api/backtest", tags=["breakout-stage-backtest"])
VERSION = "1.5.1"
HORIZONS = (5, 10, 20, 60)
STAGES = ("developing", "confirmed_breakout", "unconfirmed_breakout", "retest_candidate")
WARMUP = 100


class HistoricalStudyInput(BaseModel):
    symbol: str = Field(min_length=1, max_length=15)
    stock_bars: list[dict] = Field(min_length=161, max_length=5000)
    benchmark_bars: list[dict] = Field(min_length=161, max_length=5000)
    evaluation_step: int = Field(default=5, ge=1, le=20)


def _date(bar: dict) -> dt.date:
    value = bar.get("timestamp")
    if not isinstance(value, str):
        raise ValueError("Bar timestamp must be an ISO string")
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).date()


def _validate(bars: list[dict], name: str) -> dict[dt.date, dict]:
    result = {}
    previous = None
    for bar in bars:
        if not isinstance(bar, dict):
            raise ValueError(f"{name} contains a non-object bar")
        day = _date(bar)
        if previous is not None and day <= previous:
            raise ValueError(f"{name} must be strictly ascending with unique trading dates")
        previous = day
        for key in ("open", "high", "low", "close", "volume"):
            value = float(bar[key])
            if not math.isfinite(value) or value < 0 or (key != "volume" and value == 0):
                raise ValueError(f"{name} contains invalid {key}")
        if float(bar["high"]) < max(float(bar["open"]), float(bar["close"]), float(bar["low"])):
            raise ValueError(f"{name} contains inconsistent OHLC")
        if float(bar["low"]) > min(float(bar["open"]), float(bar["close"])):
            raise ValueError(f"{name} contains inconsistent OHLC")
        result[day] = bar
    return result


def study(symbol: str, stock_bars: list[dict], benchmark_bars: list[dict], evaluation_step: int = 5) -> dict:
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
        raise ValueError("Invalid stock symbol")
    if not 1 <= evaluation_step <= 20:
        raise ValueError("evaluation_step must be between 1 and 20")
    stock = _validate(stock_bars, "stock_bars")
    benchmark = _validate(benchmark_bars, "benchmark_bars")
    # Use only dates present in both datasets. Forward horizon = common trading sessions.
    dates = sorted(stock.keys() & benchmark.keys())
    aligned_stock = [stock[d] for d in dates]
    if len(dates) < WARMUP + max(HORIZONS) + 1:
        raise ValueError("Insufficient overlapping trading sessions: require at least 161")
    observations = defaultdict(list)
    stages_seen = defaultdict(int)
    evaluated = 0
    classification_errors = 0
    for i in range(WARMUP - 1, len(dates) - 1, evaluation_step):
        # The classifier sees only information available at the signal close.
        try:
            classification = classify_breakout(aligned_stock[:i + 1])
        except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError):
            classification_errors += 1
            continue
        evaluated += 1
        stage = classification["stage"]
        stages_seen[stage] += 1
        if stage not in STAGES:
            continue
        entry_stock = float(stock[dates[i]]["close"])
        entry_spy = float(benchmark[dates[i]]["close"])
        for horizon in HORIZONS:
            j = i + horizon
            if j >= len(dates):
                continue
            stock_return = 100 * (float(stock[dates[j]]["close"]) / entry_stock - 1)
            spy_return = 100 * (float(benchmark[dates[j]]["close"]) / entry_spy - 1)
            observations[(stage, horizon)].append({
                "signal_date": dates[i].isoformat(), "exit_date": dates[j].isoformat(),
                "signal_index": i, "stock_return_percent": stock_return,
                "benchmark_return_percent": spy_return,
                "excess_return_pp": stock_return - spy_return,
            })
    results = []
    for stage in STAGES:
        for horizon in HORIZONS:
            all_events = observations[(stage, horizon)]
            # Non-overlapping forward windows within each stage and horizon.
            nonoverlap = []
            last_exit = -1
            for event in all_events:
                if event["signal_index"] > last_exit:
                    nonoverlap.append(event)
                    last_exit = event["signal_index"] + horizon
            excess = [e["excess_return_pp"] for e in nonoverlap]
            results.append({
                "stage": stage, "horizon_trading_days": horizon,
                "raw_event_count": len(all_events), "nonoverlapping_count": len(nonoverlap),
                "mean_excess_return_pp": round(mean(excess), 4) if excess else None,
                "median_excess_return_pp": round(median(excess), 4) if excess else None,
                "positive_excess_fraction": round(sum(x > 0 for x in excess) / len(excess), 4) if excess else None,
                "mean_stock_return_percent": round(mean(e["stock_return_percent"] for e in nonoverlap), 4) if excess else None,
                "mean_benchmark_return_percent": round(mean(e["benchmark_return_percent"] for e in nonoverlap), 4) if excess else None,
            })
    return {
        "version": VERSION, "status": "EXPERIMENTAL_HISTORICAL_STAGE_STUDY",
        "symbol": symbol, "benchmark": "SPY", "aligned_sessions": len(dates),
        "first_common_date": dates[0].isoformat(), "last_common_date": dates[-1].isoformat(),
        "warmup_bars": WARMUP, "evaluation_step": evaluation_step,
        "evaluation_dates": evaluated, "classification_errors": classification_errors,
        "stage_counts": dict(stages_seen), "results": results,
        "method": "point_in_time_daily_close_stage_classification_equal_date_benchmark",
        "limitations": [
            "Research-only retrospective study; no out-of-sample validation or proven edge.",
            "No slippage, commissions, spread, market impact, taxes, or execution delay modeled.",
            "Signal close used as hypothetical entry; actual execution at that close may be impossible.",
            "Non-overlap is enforced within each stage/horizon, not across stages or symbols.",
            "Aligned common dates can skip missing sessions; horizons count common sessions.",
            "IEX partial-volume and raw/unadjusted historical data may distort classifications and returns.",
            "A small number of signals is not statistically meaningful; survivorship and selection bias remain.",
        ],
        "decision": "RESEARCH_ONLY", "recommendation_eligible": False,
        "read_only": True, "trading_enabled": False, "autopilot_enabled": False,
    }


@router.post("/breakout-stages")
def backtest_uploaded(payload: HistoricalStudyInput):
    try:
        return study(payload.symbol, payload.stock_bars, payload.benchmark_bars, payload.evaluation_step)
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise HTTPException(422, f"Invalid historical study data: {exc}") from exc


@router.get("/breakout-stages/market")
async def backtest_market(symbol: str = Query("NVDA", min_length=1, max_length=15),
                          evaluation_step: int = Query(5, ge=1, le=20)):
    symbol = symbol.strip().upper()
    if symbol == "SPY":
        raise HTTPException(422, "Choose a stock other than SPY")
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
        raise HTTPException(422, "Invalid stock symbol")
    stock_data = await fetch_bars(symbol=symbol, timeframe="1Day", limit=500, end=None)
    spy_data = await fetch_bars(symbol="SPY", timeframe="1Day", limit=500, end=None)
    try:
        output = study(symbol, stock_data["bars"], spy_data["bars"], evaluation_step)
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise HTTPException(422, f"Historical study unavailable: {exc}") from exc
    output["provider"] = "alpaca"
    output["feed"] = stock_data.get("feed")
    output["adjustment"] = stock_data.get("adjustment")
    output["stock_bars_received"] = len(stock_data["bars"])
    output["benchmark_bars_received"] = len(spy_data["bars"])
    output["pagination_warning"] = bool(stock_data.get("next_page_token") or spy_data.get("next_page_token"))
    return output
