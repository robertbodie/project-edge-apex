"""EDGE Apex v1.5.3: exploratory chronological retest holdout study.

Read-only, fixed hypothesis: 5 common-session forward horizon, retest_candidate.
No trading recommendations, execution, optimization, or statistical claims.
"""
from __future__ import annotations

import asyncio
import math
from statistics import mean, median

from fastapi import APIRouter, HTTPException, Query
from breakout_intelligence import classify_breakout
from breakout_stage_backtest import _validate, WARMUP
from market_data import bars as fetch_bars
from multi_breakout_stage_backtest import parse_symbols

router = APIRouter(prefix="/api/backtest", tags=["retest-validation"])
VERSION = "1.5.3"
DEFAULT_SYMBOLS = "AAPL,MSFT,NVDA,JPM"
HORIZON = 5


def _summarize(events: list[dict], cost_bps: float) -> dict:
    if not events:
        return {"count": 0, "mean_excess_pp": None, "median_excess_pp": None,
                "mean_net_excess_pp": None, "positive_net_fraction": None}
    gross = [e["excess_pp"] for e in events]
    net = [x - cost_bps / 100 for x in gross]  # round-trip basis points to percentage points
    return {"count": len(events), "mean_excess_pp": round(mean(gross), 4),
            "median_excess_pp": round(median(gross), 4),
            "mean_net_excess_pp": round(mean(net), 4),
            "positive_net_fraction": round(sum(x > 0 for x in net) / len(net), 4)}


def validate_symbol(symbol: str, stock_bars: list[dict], spy_bars: list[dict],
                    evaluation_step: int = 5, holdout_fraction: float = .30,
                    roundtrip_cost_bps: float = 20) -> dict:
    if not 1 <= evaluation_step <= 20 or not .2 <= holdout_fraction <= .5:
        raise ValueError("Invalid evaluation step or holdout fraction")
    if not 0 <= roundtrip_cost_bps <= 200:
        raise ValueError("Invalid trading cost")
    stock = _validate(stock_bars, "stock_bars")
    spy = _validate(spy_bars, "benchmark_bars")
    dates = sorted(stock.keys() & spy.keys())
    if len(dates) < WARMUP + 2 * HORIZON + 30:
        raise ValueError("Insufficient aligned history")
    # A fixed chronological boundary; forward exits must stay in the same partition.
    split = int(len(dates) * (1 - holdout_fraction))
    if split <= WARMUP + HORIZON:
        raise ValueError("Insufficient training history before holdout")
    candles = [stock[d] for d in dates]
    rows = {"development": {"retest": [], "baseline": []},
            "holdout": {"retest": [], "baseline": []}}
    errors = 0
    evaluated = 0
    last_signal = {"development": -1, "holdout": -1}
    for i in range(WARMUP - 1, len(dates) - HORIZON, evaluation_step):
        partition = "development" if i < split else "holdout"
        # No exit is allowed to cross the development/holdout boundary.
        if partition == "development" and i + HORIZON >= split:
            continue
        try:
            stage = classify_breakout(candles[:i + 1])["stage"]
        except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError):
            errors += 1
            continue
        evaluated += 1
        # The baseline is the same predetermined evaluation schedule, independent of stage.
        if i <= last_signal[partition]:
            continue
        s0, s1 = float(stock[dates[i]]["close"]), float(stock[dates[i + HORIZON]]["close"])
        b0, b1 = float(spy[dates[i]]["close"]), float(spy[dates[i + HORIZON]]["close"])
        excess = 100 * ((s1 / s0 - 1) - (b1 / b0 - 1))
        if not math.isfinite(excess):
            continue
        event = {"date": dates[i].isoformat(), "excess_pp": excess}
        rows[partition]["baseline"].append(event)
        if stage == "retest_candidate":
            rows[partition]["retest"].append(event)
        last_signal[partition] = i + HORIZON
    periods = {}
    for period, groups in rows.items():
        retest = _summarize(groups["retest"], roundtrip_cost_bps)
        baseline = _summarize(groups["baseline"], roundtrip_cost_bps)
        periods[period] = {
            "start_date": dates[0 if period == "development" else split].isoformat(),
            "end_date": dates[(split - 1) if period == "development" else -1].isoformat(),
            "retest": retest, "scheduled_date_baseline": baseline,
            "retest_minus_baseline_net_pp": (
                round(retest["mean_net_excess_pp"] - baseline["mean_net_excess_pp"], 4)
                if retest["count"] and baseline["count"] else None),
        }
    return {"symbol": symbol, "aligned_sessions": len(dates),
            "evaluation_dates": evaluated, "classification_errors": errors,
            "periods": periods}


def aggregate(studies: list[dict]) -> dict:
    out = {}
    for period in ("development", "holdout"):
        values = [s["periods"][period]["retest_minus_baseline_net_pp"] for s in studies]
        values = [v for v in values if v is not None]
        retest_counts = [s["periods"][period]["retest"]["count"] for s in studies]
        out[period] = {"contributing_symbols": len(values),
                       "total_retest_events": sum(retest_counts),
                       "equal_symbol_mean_retest_minus_baseline_net_pp": round(mean(values), 4) if values else None,
                       "positive_symbol_fraction": round(sum(v > 0 for v in values) / len(values), 4) if values else None}
    return out


@router.get("/retest-validation/market")
async def retest_validation_market(
    symbols: str = Query(DEFAULT_SYMBOLS, min_length=3, max_length=80),
    evaluation_step: int = Query(5, ge=1, le=20),
    holdout_fraction: float = Query(.30, ge=.2, le=.5),
    roundtrip_cost_bps: float = Query(20, ge=0, le=200),
):
    try:
        requested = parse_symbols(symbols)  # bounded to 2–4 symbols
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    benchmark = await fetch_bars(symbol="SPY", timeframe="1Day", limit=500, end=None)
    spy_bars = benchmark.get("bars") or []
    if not spy_bars:
        raise HTTPException(502, "SPY benchmark unavailable")
    semaphore = asyncio.Semaphore(2)

    async def run_one(symbol: str):
        async with semaphore:
            try:
                data = await fetch_bars(symbol=symbol, timeframe="1Day", limit=500, end=None)
                result = validate_symbol(symbol, data["bars"], spy_bars,
                                         evaluation_step, holdout_fraction, roundtrip_cost_bps)
                result["pagination_warning"] = bool(data.get("next_page_token"))
                return result, None
            except HTTPException as exc:
                return None, {"symbol": symbol, "reason": "market_data_unavailable", "status_code": exc.status_code}
            except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError) as exc:
                return None, {"symbol": symbol, "reason": "invalid_or_insufficient_history", "detail": str(exc)[:180]}

    results = await asyncio.gather(*(run_one(symbol) for symbol in requested))
    studies = [result for result, error in results if result is not None]
    failures = [error for result, error in results if error is not None]
    return {
        "version": VERSION, "status": "complete" if not failures else "partial" if studies else "no_successful_symbols",
        "symbols": requested, "successful_symbols": [s["symbol"] for s in studies],
        "failures": failures, "benchmark": "SPY", "signal": "retest_candidate",
        "forward_horizon_trading_days": HORIZON, "evaluation_step": evaluation_step,
        "holdout_fraction": holdout_fraction, "roundtrip_cost_bps": roundtrip_cost_bps,
        "entry_assumption": "signal_close_hypothetical", "aggregate": aggregate(studies),
        "per_symbol": studies, "benchmark_pagination_warning": bool(benchmark.get("next_page_token")),
        "limitations": [
            "Exploratory holdout, not independent prospective or preregistered validation: hypothesis chosen after examining prior results.",
            "Same-date baseline is scheduled-date performance, not randomized or stage-matched controls.",
            "Non-overlap within each symbol and partition only; stocks remain correlated.",
            "Four or fewer selected stocks; selection and survivorship bias remain.",
            "IEX partial volume and unadjusted prices may distort classifications and returns.",
            "Signal-close execution is hypothetical; round-trip cost is a sensitivity assumption, not measured fills.",
            "Historical pagination is not followed; the requested 500 bars may be truncated.",
            "No confidence intervals, statistical significance, or proven trading edge.",
        ],
        "decision": "RESEARCH_ONLY", "recommendation_eligible": False,
        "read_only": True, "trading_enabled": False, "autopilot_enabled": False,
    }
