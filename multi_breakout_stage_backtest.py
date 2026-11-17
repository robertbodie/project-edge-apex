"""EDGE Apex v1.5.2: multi-symbol breakout-stage research, read-only.

Aggregates per-symbol non-overlapping estimates with equal symbol weighting.
No trading decisions or inference of statistical significance.
"""
from __future__ import annotations

import asyncio
import re
from statistics import mean, median

from fastapi import APIRouter, HTTPException, Query
from breakout_stage_backtest import study, HORIZONS, STAGES
from market_data import bars as fetch_bars

router = APIRouter(prefix="/api/backtest", tags=["multi-breakout-stage-backtest"])
VERSION = "1.5.2"
DEFAULT_SYMBOLS = "AAPL,MSFT,NVDA,JPM"
MAX_SYMBOLS = 4


def parse_symbols(value: str) -> list[str]:
    symbols = [x.strip().upper() for x in value.split(",")]
    if not 2 <= len(symbols) <= MAX_SYMBOLS:
        raise ValueError("Supply 2 to 4 comma-separated symbols")
    if len(set(symbols)) != len(symbols):
        raise ValueError("Duplicate symbols are not permitted")
    if any(not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", x) or x == "SPY" for x in symbols):
        raise ValueError("Symbols must be valid non-SPY tickers")
    return symbols


def aggregate(studies: list[dict]) -> list[dict]:
    output = []
    for stage in STAGES:
        for horizon in HORIZONS:
            rows = [next(r for r in s["results"] if r["stage"] == stage and r["horizon_trading_days"] == horizon) for s in studies]
            usable = [r for r in rows if r["nonoverlapping_count"] > 0 and r["mean_excess_return_pp"] is not None]
            vals = [r["mean_excess_return_pp"] for r in usable]
            output.append({
                "stage": stage,
                "horizon_trading_days": horizon,
                "contributing_symbols": len(usable),
                "total_nonoverlapping_within_symbol": sum(r["nonoverlapping_count"] for r in usable),
                "total_raw_events": sum(r["raw_event_count"] for r in rows),
                "equal_symbol_mean_excess_return_pp": round(mean(vals), 4) if vals else None,
                "median_symbol_mean_excess_return_pp": round(median(vals), 4) if vals else None,
                "positive_symbol_fraction": round(sum(v > 0 for v in vals) / len(vals), 4) if vals else None,
                "equal_symbol_mean_stock_return_percent": round(mean(r["mean_stock_return_percent"] for r in usable), 4) if vals else None,
                "equal_symbol_mean_benchmark_return_percent": round(mean(r["mean_benchmark_return_percent"] for r in usable), 4) if vals else None,
                "per_symbol": [{"symbol": s["symbol"], "nonoverlapping_count": r["nonoverlapping_count"], "mean_excess_return_pp": r["mean_excess_return_pp"]} for s, r in zip(studies, rows)],
            })
    return output


@router.get("/breakout-stages/multi-market")
async def multi_market_breakout_stages(
    symbols: str = Query(DEFAULT_SYMBOLS, min_length=3, max_length=80),
    evaluation_step: int = Query(5, ge=1, le=20),
):
    try:
        requested = parse_symbols(symbols)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    # One SPY request shared across all studies; stock requests are bounded.
    benchmark = await fetch_bars(symbol="SPY", timeframe="1Day", limit=500, end=None)
    spy_bars = benchmark.get("bars") or []
    if not spy_bars:
        raise HTTPException(502, "SPY benchmark bars unavailable")
    semaphore = asyncio.Semaphore(2)

    async def run_one(symbol: str):
        async with semaphore:
            try:
                data = await fetch_bars(symbol=symbol, timeframe="1Day", limit=500, end=None)
                report = study(symbol, data["bars"], spy_bars, evaluation_step)
                report.update({"provider": "alpaca", "feed": data.get("feed"), "adjustment": data.get("adjustment"),
                               "stock_bars_received": len(data["bars"]), "pagination_warning": bool(data.get("next_page_token"))})
                return report, None
            except HTTPException as exc:
                return None, {"symbol": symbol, "status_code": exc.status_code, "reason": "market_data_unavailable"}
            except (ValueError, KeyError, TypeError, OverflowError, ZeroDivisionError) as exc:
                return None, {"symbol": symbol, "reason": "invalid_or_insufficient_history", "detail": str(exc)[:180]}

    outcomes = await asyncio.gather(*(run_one(s) for s in requested))
    studies = [s for s, error in outcomes if s is not None]
    failures = [error for s, error in outcomes if error is not None]
    return {
        "version": VERSION,
        "status": "complete" if not failures else "partial" if studies else "no_successful_symbols",
        "requested_symbols": requested,
        "successful_symbols": [s["symbol"] for s in studies],
        "failures": failures,
        "benchmark": "SPY",
        "evaluation_step": evaluation_step,
        "forward_horizons_trading_days": list(HORIZONS),
        "aggregation": "equal_weight_per_symbol_of_within_symbol_nonoverlapping_window_means",
        "aggregate_results": aggregate(studies),
        "per_symbol_studies": studies,
        "benchmark_bars_received": len(spy_bars),
        "benchmark_pagination_warning": bool(benchmark.get("next_page_token")),
        "limitations": [
            "Four or fewer user-selected symbols: selection and survivorship bias; not out-of-sample evidence.",
            "Non-overlapping windows are enforced only within each symbol/stage/horizon; cross-symbol and cross-stage samples may overlap and be correlated.",
            "Equal symbol weighting is descriptive, not a tradeable portfolio return or a statistical significance test.",
            "Alpaca IEX partial volume and raw/unadjusted prices can distort stage classifications and returns.",
            "Historical-data pagination is not followed; coverage may be truncated.",
            "Signal-close entries are hypothetical; spreads, slippage, costs and execution delay are not modeled.",
            "Experimental research only; no proven predictive advantage or trading recommendation.",
        ],
        "decision": "RESEARCH_ONLY", "recommendation_eligible": False,
        "read_only": True, "trading_enabled": False, "autopilot_enabled": False,
    }
