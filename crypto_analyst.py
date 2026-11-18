"""Deterministic, evidence-grounded crypto research explanations.

This is the safe foundation for a future AI analyst. It does not call an LLM,
infer unreported probabilities, forecast prices, or recommend trades.
"""
from fastapi import APIRouter, HTTPException, Query
from crypto_research import PAIRS
from crypto_validation import backtest, fetch_extended_history
import datetime as dt
import httpx
import logging

router = APIRouter(prefix="/api/crypto", tags=["crypto-analyst"])
log = logging.getLogger("edge-apex.crypto-analyst")


def explain_research(pair, report):
    """Pure function: every numeric statement comes from validated report fields."""
    count = report["trade_count"]
    regimes = report["market_regime_summary"]
    period = report["history_bars"]
    fee = report["fee_bps_per_side"]
    slip = report["slippage_bps_per_side"]
    facts = [
        f"{pair} historical sample contains {period} completed hourly candles.",
        f"The fixed descriptive rule produced {count} hypothetical, non-overlapping trades.",
        f"Results model {fee} basis points of fees and {slip} basis points of slippage on each side.",
    ]
    if count:
        facts.append(
            f"Mean net return per hypothetical trade: {report['mean_trade_net_pct']}%; "
            f"win rate: {report['win_rate_pct']}%."
        )
    else:
        facts.append("No hypothetical trades met the fixed research conditions in this sample.")
    for name in ("bullish", "bearish", "sideways"):
        data = regimes[name]
        if data["trade_count"]:
            facts.append(
                f"In the {name} trailing-price regime, {data['trade_count']} hypothetical trades "
                f"had a mean net return of {data['mean_trade_net_pct']}%."
            )
    partition = report["chronological_evaluation_partition"]
    facts.append(
        f"Fixed chronological 70/30 diagnostic: earlier period {partition['earlier_period']['trade_count']} "
        f"trades, later period {partition['later_period']['trade_count']} trades; "
        f"{partition['excluded_boundary_crossing_trades']} boundary-crossing trades excluded."
    )
    warnings = [
        "Historical associations are not predictions or evidence of a reliable trading edge.",
        "Regimes use trailing 72-hour returns and do not forecast future conditions.",
        "The 70/30 chronological partition is descriptive, not an independent untouched holdout or a statistical significance test.",
        "Results omit changing spreads, market impact, funding and execution uncertainty.",
    ]
    if count < 10:
        warnings.insert(0, "Fewer than 10 trades: the sample is too small for meaningful performance inference.")
    return {
        "pair": pair,
        "analyst_type": "deterministic_evidence_summary",
        "ai_model_used": False,
        "forecast_available": False,
        "trade_recommendation": False,
        "read_only": True,
        "evidence_status": "insufficient_trades" if count < 10 else "exploratory_only",
        "facts": facts,
        "warnings": warnings,
        "research": {
            "history_bars": period,
            "trade_count": count,
            "mean_trade_net_pct": report["mean_trade_net_pct"],
            "win_rate_pct": report["win_rate_pct"],
            "market_regime_summary": regimes,
            "chronological_evaluation_partition": partition,
        },
    }


@router.get("/analyst")
async def analyst(pair: str = Query(default="BTC-USD"), days: int = Query(default=30, ge=7, le=30)):
    if pair not in PAIRS or days not in (7, 14, 30):
        raise HTTPException(422, "Choose a supported pair and 7, 14, or 30 days")
    now = dt.datetime.now(dt.timezone.utc)
    try:
        async with httpx.AsyncClient(timeout=20.0, headers={
            "Accept": "application/json", "User-Agent": "EDGE-Apex-Research/0.9"
        }) as client:
            raw = await fetch_extended_history(client, pair, now, days)
        report = backtest(raw, now)
    except (httpx.HTTPError, ValueError, TypeError, OverflowError) as exc:
        log.warning("Analyst history unavailable for %s: %s", pair, type(exc).__name__)
        raise HTTPException(503, "Historical evidence unavailable or incomplete") from None
    return explain_research(pair, report)
