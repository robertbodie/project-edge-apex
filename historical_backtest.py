"""EDGE Apex v1.4.0 — bounded, read-only historical signal study.

POST supplied, chronological daily OHLCV for one symbol and SPY. No market
fetches, orders, storage, scheduled jobs, or simulated execution. Returns
close-to-close forward outcomes, NOT executable trading performance.
"""
from __future__ import annotations

import math
import asyncio
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from technical_analysis import analyze_bars
from opportunity_scoring import score_opportunities

router = APIRouter(prefix="/api/backtest", tags=["historical-backtest"])
VERSION = "1.4.3"
HORIZONS = (5, 10, 20, 60)


class Candle(BaseModel):
    timestamp: str = Field(min_length=8, max_length=40)
    open: float
    high: float
    low: float
    close: float
    volume: float


class BacktestRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=15, pattern=r"^[A-Za-z0-9.\-]+$")
    bars: list[Candle] = Field(min_length=161, max_length=500)
    spy_bars: list[Candle] = Field(min_length=161, max_length=500)
    evaluation_step: int = Field(default=5, ge=1, le=20)
    warmup_bars: int = Field(default=100, ge=51, le=200)


def _validate_bars(rows: list[dict], name: str) -> None:
    stamps = [r["timestamp"] for r in rows]
    if stamps != sorted(stamps) or len(stamps) != len(set(stamps)):
        raise HTTPException(422, f"{name}: timestamps must be unique and increasing")
    for r in rows:
        numbers = [r[k] for k in ("open", "high", "low", "close", "volume")]
        if any(isinstance(x, bool) or not math.isfinite(x) for x in numbers):
            raise HTTPException(422, f"{name}: nonfinite OHLCV")
        if min(numbers[:4]) <= 0 or numbers[4] < 0:
            raise HTTPException(422, f"{name}: invalid OHLCV")
        if r["high"] < max(r["open"], r["close"]) or r["low"] > min(r["open"], r["close"]):
            raise HTTPException(422, f"{name}: inconsistent OHLCV")


def _date(value: str) -> str:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        raise HTTPException(422, "Invalid timestamp; ISO 8601 required") from None


def _summarize(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "mean_percent": None, "median_percent": None, "positive_rate_percent": None}
    ordered = sorted(values)
    n = len(values)
    median = (ordered[(n - 1) // 2] + ordered[n // 2]) / 2
    return {"n": n, "mean_percent": round(sum(values) / n, 3),
            "median_percent": round(median, 3),
            "positive_rate_percent": round(100 * sum(v > 0 for v in values) / n, 2)}


def _max_drawdown(closes: list[float]) -> float:
    peak = closes[0]
    worst = 0.0
    for close in closes[1:]:
        peak = max(peak, close)
        worst = min(worst, (close / peak - 1) * 100)
    return round(worst, 3)


def run_backtest(symbol: str, bars: list[dict], spy_bars: list[dict],
                 warmup_bars: int = 100, evaluation_step: int = 5) -> dict:
    """Pure computation; historical scoring uses bars[:i+1] only."""
    _validate_bars(bars, "bars")
    _validate_bars(spy_bars, "spy_bars")
    symbol_dates = [_date(r["timestamp"]) for r in bars]
    spy_dates = [_date(r["timestamp"]) for r in spy_bars]
    if len(set(symbol_dates)) != len(symbol_dates) or len(set(spy_dates)) != len(spy_dates):
        raise HTTPException(422, "Only one daily candle per calendar date is allowed")
    if symbol_dates != sorted(symbol_dates) or spy_dates != sorted(spy_dates):
        raise HTTPException(422, "Daily dates must be chronological")
    spy_by_date = {d: r for d, r in zip(spy_dates, spy_bars)}
    # Exact calendar-date alignment: no forward filling or fabricated SPY prices.
    samples: list[dict[str, Any]] = []
    skipped = defaultdict(int)
    end_index = len(bars) - max(HORIZONS) - 1
    for i in range(warmup_bars - 1, end_index + 1, evaluation_step):
        try:
            indicators = analyze_bars(bars[:i + 1])
            scoring = score_opportunities(indicators)
        except (ValueError, KeyError, TypeError, ZeroDivisionError):
            skipped["invalid_indicator_window"] += 1
            continue
        date = symbol_dates[i]
        start_spy = spy_by_date.get(date)
        if start_spy is None:
            skipped["missing_spy_signal_date"] += 1
            continue
        outcomes = {}
        for horizon in HORIZONS:
            j = i + horizon
            end_date = symbol_dates[j]
            end_spy = spy_by_date.get(end_date)
            if end_spy is None:
                outcomes = None
                skipped["missing_spy_horizon_date"] += 1
                break
            stock_return = 100 * (bars[j]["close"] / bars[i]["close"] - 1)
            benchmark_return = 100 * (end_spy["close"] / start_spy["close"] - 1)
            outcomes[str(horizon)] = {
                "stock_return_percent": round(stock_return, 3),
                "spy_return_percent": round(benchmark_return, 3),
                "excess_return_percentage_points": round(stock_return - benchmark_return, 3),
                "max_close_drawdown_percent": _max_drawdown([r["close"] for r in bars[i:j + 1]]),
            }
        if outcomes is None:
            continue
        strategy_scores = {item["strategy"]: item["score"] for item in scoring["all_strategies"]}
        score = scoring["best_score"]
        bucket = "80_100" if score >= 80 else ("60_79" if score >= 60 else "0_59")
        samples.append({"date": date, "symbol": symbol.upper(),
                        "score": score, "bucket": bucket,
                        "best_strategy": scoring["best_strategy"],
                        "strategy_scores": strategy_scores,
                        "outcomes": outcomes})

    summary = {}
    for bucket in ("0_59", "60_79", "80_100"):
        group = [s for s in samples if s["bucket"] == bucket]
        summary[bucket] = {"observations": len(group), "horizons": {
            str(h): {
                "stock": _summarize([s["outcomes"][str(h)]["stock_return_percent"] for s in group]),
                "spy": _summarize([s["outcomes"][str(h)]["spy_return_percent"] for s in group]),
                "excess": _summarize([s["outcomes"][str(h)]["excess_return_percentage_points"] for s in group]),
                "drawdown": _summarize([s["outcomes"][str(h)]["max_close_drawdown_percent"] for s in group]),
            } for h in HORIZONS}}
    # Per-strategy evaluation uses each strategy's own score, not the maximum
    # across all strategies. A signal is qualified at the existing 80 threshold.
    strategy_analysis = {}
    for strategy in ("trend_continuation", "breakout", "pullback", "reversal"):
        qualified = [s for s in samples if s["strategy_scores"][strategy] >= 80]
        strategy_horizons = {}
        for h in HORIZONS:
            key = str(h)
            # Greedy non-overlap: require at least h stock trading sessions
            # between accepted signals. Calendar days would be incorrect.
            dates_to_indices = {d: idx for idx, d in enumerate(symbol_dates)}
            independent = []
            last_index = -h - 1
            for sample in qualified:
                index = dates_to_indices[sample["date"]]
                if index >= last_index + h:
                    independent.append(sample)
                    last_index = index
            def describe(group):
                return {
                    "stock": _summarize([s["outcomes"][key]["stock_return_percent"] for s in group]),
                    "spy": _summarize([s["outcomes"][key]["spy_return_percent"] for s in group]),
                    "excess": _summarize([s["outcomes"][key]["excess_return_percentage_points"] for s in group]),
                    "drawdown": _summarize([s["outcomes"][key]["max_close_drawdown_percent"] for s in group]),
                }
            strategy_horizons[key] = {
                "all_qualified": describe(qualified),
                "non_overlapping": describe(independent),
                "non_overlapping_dates": [s["date"] for s in independent],
            }
        strategy_analysis[strategy] = {
            "qualified_observations": len(qualified),
            "threshold": 80,
            "horizons": strategy_horizons,
        }

    return {
        "version": VERSION, "status": "EXPERIMENTAL_HISTORICAL_SIGNAL_STUDY",
        "symbol": symbol.upper(), "benchmark": "SPY", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
        "recommendation_eligible": False, "source": "USER_SUPPLIED_DAILY_BARS_UNVERIFIED",
        "scoring_functions": ["technical_analysis.analyze_bars", "opportunity_scoring.score_opportunities"],
        "evaluation_step": evaluation_step, "warmup_bars": warmup_bars,
        "forward_horizons_trading_days": list(HORIZONS),
        "observations": len(samples), "skipped": dict(skipped),
        "score_buckets": summary, "strategy_analysis": strategy_analysis, "samples": samples[:100],
        "sample_count_returned": min(len(samples), 100),
        "limitations": [
            "Supplied OHLCV and SPY prices are not independently verified.",
            "Historical scores use only candles at or before the signal date; future closes are used only for outcomes.",
            "Close-to-close forward returns assume observation at the signal close, not an executable fill.",
            "No commissions, spreads, slippage, taxes, dividends, or corporate-action adjustment verification.",
            "Potential survivorship and selection bias; the input universe is one selected symbol.",
            "Overlapping forward horizons and repeated signals are statistically dependent.",
            "Non-overlapping samples use a greedy first-signal selection for each strategy and horizon; sample sizes can be small.",
            "Multiple strategy comparisons can create false positives; no statistical significance or out-of-sample validation is claimed.",
            "IEX volume may be partial; relative-volume signals may differ from consolidated data.",
            "Maximum drawdown uses daily closing prices only, not intraday lows.",
            "No out-of-sample testing, significance estimates, or evidence of a profitable trading edge.",
        ],
    }


@router.post("/study")
async def historical_signal_study(request: BacktestRequest):
    if request.warmup_bars + max(HORIZONS) > len(request.bars):
        raise HTTPException(422, "Need at least warmup_bars + 60 symbol candles")
    return run_backtest(
        request.symbol,
        [r.model_dump() for r in request.bars],
        [r.model_dump() for r in request.spy_bars],
        request.warmup_bars, request.evaluation_step,
    )


@router.get("/study/market")
async def historical_market_study(
    symbol: str = Query(..., min_length=1, max_length=15, pattern=r"^[A-Za-z0-9.\-]+$"),
    evaluation_step: int = Query(5, ge=1, le=20),
    warmup_bars: int = Query(100, ge=51, le=200),
):
    """Fetch bounded Alpaca IEX daily candles; study historical signals only."""
    from market_data import bars as fetch_bars

    symbol = symbol.upper()
    if symbol == "SPY":
        raise HTTPException(422, "Choose a symbol other than benchmark SPY")

    # The existing market_data.bars implementation enforces eligibility,
    # credentials, a 540-calendar-day window, and a 500-bar upper bound.
    stock, spy = await asyncio.gather(
        fetch_bars(symbol=symbol, timeframe="1Day", limit=500, end=None),
        fetch_bars(symbol="SPY", timeframe="1Day", limit=500, end=None),
    )
    if stock.get("next_page_token") or spy.get("next_page_token"):
        raise HTTPException(503, "Historical provider returned incomplete pages; study refused")
    if stock.get("feed") != "iex" or spy.get("feed") != "iex":
        raise HTTPException(502, "Unexpected market-data feed")
    if stock.get("adjustment") != "raw" or spy.get("adjustment") != "raw":
        raise HTTPException(502, "Unexpected price adjustment")
    candles, benchmark = stock["bars"], spy["bars"]
    if len(candles) < warmup_bars + max(HORIZONS):
        raise HTTPException(422, "Not enough historical stock candles for warmup and 60-day outcomes")
    if len(benchmark) < warmup_bars + max(HORIZONS):
        raise HTTPException(422, "Not enough historical SPY candles")

    result = run_backtest(symbol, candles, benchmark, warmup_bars, evaluation_step)
    result["source"] = "ALPACA_IEX_DAILY_RAW_UNVERIFIED"
    result["market_data"] = {
        "provider": "alpaca", "feed": "iex", "adjustment": "raw",
        "stock_bars": len(candles), "spy_bars": len(benchmark),
        "stock_first_bar": stock.get("first_bar"),
        "stock_latest_bar": stock.get("latest_bar"),
        "spy_first_bar": spy.get("first_bar"),
        "spy_latest_bar": spy.get("latest_bar"),
        "provider_window_start": stock.get("window_start"),
        "provider_window_end": stock.get("window_end"),
    }
    result["limitations"].insert(0, "Alpaca IEX data is partial-market and unadjusted; splits and dividends can distort historical returns and scores.")
    return result


@router.get("/study/multi-market")
async def historical_multi_market_study(
    symbols: str = Query("AAPL,MSFT,NVDA,JPM", min_length=1, max_length=90),
    evaluation_step: int = Query(5, ge=1, le=20),
    warmup_bars: int = Query(100, ge=51, le=200),
):
    """Small, bounded multi-stock study; research only, no execution."""
    import re
    from market_data import bars as fetch_bars

    requested = [s.strip().upper() for s in symbols.split(",")]
    if not 2 <= len(requested) <= 4 or len(set(requested)) != len(requested):
        raise HTTPException(422, "Provide 2 to 4 distinct symbols")
    if any(not re.fullmatch(r"[A-Z0-9.-]{1,15}", s) or s == "SPY" for s in requested):
        raise HTTPException(422, "Invalid symbol or SPY used as study symbol")

    # Limit concurrent Alpaca requests, and reuse the same SPY sample for all stocks.
    semaphore = asyncio.Semaphore(2)

    async def get_one(symbol):
        async with semaphore:
            return await fetch_bars(symbol=symbol, timeframe="1Day", limit=500, end=None)

    fetched = await asyncio.gather(
        get_one("SPY"), *(get_one(s) for s in requested),
        return_exceptions=True,
    )
    spy = fetched[0]
    if isinstance(spy, Exception):
        if isinstance(spy, HTTPException):
            raise spy
        raise HTTPException(503, "Benchmark retrieval failed")
    if spy.get("next_page_token") or spy.get("feed") != "iex" or spy.get("adjustment") != "raw":
        raise HTTPException(503, "Benchmark data incomplete or unexpected")
    benchmark = spy["bars"]

    studies = {}
    failures = {}
    for symbol, fetched_stock in zip(requested, fetched[1:]):
        if isinstance(fetched_stock, Exception):
            failures[symbol] = "Market data unavailable"
            continue
        if (fetched_stock.get("next_page_token")
                or fetched_stock.get("feed") != "iex"
                or fetched_stock.get("adjustment") != "raw"):
            failures[symbol] = "Incomplete or unexpected provider data"
            continue
        candles = fetched_stock["bars"]
        if min(len(candles), len(benchmark)) < warmup_bars + max(HORIZONS):
            failures[symbol] = "Insufficient daily history"
            continue
        try:
            studies[symbol] = run_backtest(
                symbol, candles, benchmark, warmup_bars, evaluation_step
            )
        except (HTTPException, ValueError, KeyError, TypeError):
            failures[symbol] = "Historical study validation failed"

    strategies = ("trend_continuation", "breakout", "pullback", "reversal")
    combined = {}
    for strategy in strategies:
        horizons = {}
        for horizon in HORIZONS:
            h = str(horizon)
            per_symbol = {}
            for symbol, study in studies.items():
                stats = study["strategy_analysis"][strategy]["horizons"][h]["non_overlapping"]
                count = stats["excess"]["n"]
                per_symbol[symbol] = {
                    "n": count,
                    "mean_excess_percentage_points": stats["excess"]["mean_percent"],
                    "mean_stock_return_percent": stats["stock"]["mean_percent"],
                    "mean_spy_return_percent": stats["spy"]["mean_percent"],
                }
            eligible = [v["mean_excess_percentage_points"] for v in per_symbol.values()
                        if v["n"] and v["mean_excess_percentage_points"] is not None]
            horizons[h] = {
                "symbols_with_qualified_windows": len(eligible),
                "non_overlapping_windows_total": sum(v["n"] for v in per_symbol.values()),
                "equal_symbol_weight_mean_excess_percentage_points": (
                    round(sum(eligible) / len(eligible), 3) if eligible else None
                ),
                "per_symbol": per_symbol,
            }
        combined[strategy] = {"horizons": horizons}

    return {
        "version": VERSION,
        "status": "EXPERIMENTAL_MULTI_SYMBOL_HISTORICAL_STUDY",
        "requested_symbols": requested,
        "successful_symbols": list(studies),
        "failed_symbols": failures,
        "benchmark": "SPY",
        "evaluation_step": evaluation_step,
        "warmup_bars": warmup_bars,
        "forward_horizons_trading_days": list(HORIZONS),
        "provider": "alpaca",
        "feed": "iex",
        "adjustment": "raw",
        "aggregation": "equal_weight_per_symbol_of_non_overlapping_window_means",
        "strategy_comparison": combined,
        "per_symbol": {
            symbol: {
                "observations": study["observations"],
                "skipped": study["skipped"],
                "strategy_analysis": study["strategy_analysis"],
            } for symbol, study in studies.items()
        },
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "recommendation_eligible": False,
        "limitations": [
            "Exploratory study, not a prediction, profitability estimate, or trade recommendation.",
            "Only 2–4 user-selected currently active stocks; substantial survivorship and selection bias.",
            "Alpaca IEX partial-volume raw candles; splits, dividends and corporate actions are unadjusted.",
            "Signal-date close is not an executable entry; no costs, spreads, slippage, or taxes.",
            "Per-symbol non-overlapping windows may still share market regimes and are not statistically independent.",
            "Equal-symbol-weight means give each symbol equal weight regardless of signal count.",
            "Multiple comparisons, short history, and no out-of-sample holdout; no statistical edge established.",
        ],
    }
