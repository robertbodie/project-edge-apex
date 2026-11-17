"""EDGE Apex v1.4.4 — experimental read-only breakout intelligence.

Uses existing authenticated Alpaca market-data path and technical indicators.
Detection heuristics are not validated forecasts or trade recommendations.
No orders, writes, background work, or scheduling.
"""
from __future__ import annotations

import math
import re
from fastapi import APIRouter, HTTPException, Query
from market_data import bars as fetch_bars
from technical_analysis import analyze_bars
from opportunity_scoring import score_opportunities

router = APIRouter(prefix="/api/breakout", tags=["breakout-intelligence"])
VERSION = "1.4.4"


def classify_breakout(candles: list[dict]) -> dict:
    """Classify last completed daily bar using past/current bars only."""
    if len(candles) < 75:
        raise ValueError("At least 75 daily candles required")
    indicators = analyze_bars(candles)
    scoring = score_opportunities(indicators)
    latest = candles[-1]
    close = float(latest["close"])
    resistance = max(float(b["high"]) for b in candles[-21:-1])
    support = min(float(b["low"]) for b in candles[-21:-1])
    distance_pct = 100 * (close / resistance - 1)
    # Compare two *prior* ten-day ranges: compression is observable at the signal close.
    recent = candles[-11:-1]
    older = candles[-21:-11]
    recent_range = max(b["high"] for b in recent) - min(b["low"] for b in recent)
    older_range = max(b["high"] for b in older) - min(b["low"] for b in older)
    compression_ratio = recent_range / older_range if older_range > 0 else None
    compressed = compression_ratio is not None and compression_ratio <= 0.8
    rvol = indicators["relative_volume"]
    momentum = indicators["momentum_20_percent"]
    breakout = close > resistance
    # Retest: a breakout in the prior 10 completed sessions, followed by a return
    # near its then-known resistance, without a decisive close below it.
    retest_level = None
    for j in range(len(candles) - 2, max(20, len(candles) - 12), -1):
        prior_resistance = max(float(b["high"]) for b in candles[j-20:j])
        if candles[j]["close"] > prior_resistance:
            retest_level = prior_resistance
            break
    retesting = (
        not breakout and retest_level is not None
        and abs(close / retest_level - 1) <= 0.025
        and close >= retest_level * 0.98
    )
    developing = (
        not breakout and not retesting
        and -3.0 <= distance_pct <= 0
        and compressed and momentum > 0
    )
    if breakout:
        stage = "confirmed_breakout" if rvol is not None and rvol >= 1.5 else "unconfirmed_breakout"
    elif retesting:
        stage = "retest_candidate"
    elif developing:
        stage = "developing"
    else:
        stage = "no_setup"
    flags = {
        "near_resistance": -3.0 <= distance_pct <= 0,
        "prior_range_compression": compressed,
        "positive_20_day_momentum": momentum > 0,
        "above_sma50": indicators["above_sma50"],
        "relative_volume_at_least_1_5": rvol is not None and rvol >= 1.5,
        "closed_above_prior_20_day_high": breakout,
    }
    # Diagnostic score, deliberately separate from the existing 0–100 strategy score.
    evidence_count = sum(flags.values())
    return {
        "version": VERSION,
        "as_of": indicators["latest_timestamp"],
        "stage": stage,
        "resistance_20": round(resistance, 4),
        "support_20": round(support, 4),
        "distance_to_resistance_percent": round(distance_pct, 3),
        "prior_range_compression_ratio": round(compression_ratio, 3) if compression_ratio is not None else None,
        "retest_reference_level": round(retest_level, 4) if retest_level is not None else None,
        "conditions": flags,
        "conditions_met": evidence_count,
        "conditions_total": len(flags),
        "existing_breakout_strategy": next(s for s in scoring["all_strategies"] if s["strategy"] == "breakout"),
        "indicators": {"latest_close": close, "rsi14": indicators["rsi14"],
                       "atr_percent": indicators["atr_percent"],
                       "relative_volume": rvol, "momentum_20_percent": momentum},
        "data_limitations": [
            "Heuristic stage classification; predictive value not established.",
            "IEX feed provides partial market volume coverage.",
            "Raw, unadjusted prices may be distorted by splits and other corporate actions.",
            "Daily-close classification is not an intraday early-warning signal.",
            "Retest classification is approximate and may miss or misclassify patterns.",
        ],
        "decision": "RESEARCH_ONLY",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
    }


@router.get("/analyze")
async def breakout_analysis(symbol: str = Query(..., min_length=1, max_length=15)):
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")
    result = await fetch_bars(symbol=symbol, timeframe="1Day", limit=100, end=None)
    candles = result["bars"]
    if len(candles) < 75:
        raise HTTPException(422, "Insufficient historical daily candles")
    try:
        assessment = classify_breakout(candles)
    except (ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
        raise HTTPException(422, f"Breakout analysis unavailable: {exc}") from exc
    assessment.update({"symbol": symbol, "feed": result["feed"],
                       "adjustment": result["adjustment"], "bars_used": len(candles)})
    return assessment
