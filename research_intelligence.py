"""EDGE Apex v0.9.14 — read-only, evidence-gated research synthesis.

Combines existing valuation and technical research without issuing orders,
investment scores, forecasts, or actionable buy/sell recommendations.
"""
import datetime as dt
import math
import re

from fastapi import APIRouter, HTTPException, Query
from valuation_research import valuation_research
from market_data import analyze_symbol

router = APIRouter(prefix="/api/research", tags=["investment-intelligence"])


def _finite(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _safe_metric(obj, key):
    value = (obj or {}).get(key)
    return value if _finite(value) else None


def synthesize_research(valuation, technical=None, technical_error=None):
    """Pure deterministic synthesis; can be tested without live providers."""
    gate = valuation.get("evidence_quality_gate") or {}
    checks = gate.get("calculation_checks") or {}
    metrics = valuation.get("indicative_valuation") or {}
    ttm = valuation.get("ttm_financial_evidence") or {}
    warnings = (valuation.get("data_quality") or {}).get("warnings") or []

    blockers = list(gate.get("blocking_issues") or [])
    unresolved = list(gate.get("unresolved_verification") or [])
    if not gate:
        blockers.append("evidence_quality_gate_missing")
    if valuation.get("valuation_verified") is not False:
        blockers.append("valuation_verification_state_unexpected")
    if gate.get("eligible_for_investment_recommendation") is not False:
        blockers.append("recommendation_gate_not_explicitly_closed")

    rev = _safe_metric(ttm.get("revenue"), "value")
    income = _safe_metric(ttm.get("net_income"), "value")
    margin = round(100 * income / rev, 2) if rev and rev > 0 and income is not None else None
    pe = _safe_metric(metrics, "ttm_price_to_earnings")
    ps = _safe_metric(metrics, "ttm_price_to_sales")
    fcf_yield = _safe_metric(metrics, "ttm_fcf_yield_percent")

    observations = []
    if margin is not None:
        observations.append({"category": "profitability", "metric": "ttm_net_margin_percent",
                             "value": margin, "interpretation": "TTM net income divided by TTM revenue; not a forecast."})
    for key, value in (("ttm_pe", pe), ("ttm_price_to_sales", ps),
                       ("ttm_fcf_yield_percent", fcf_yield)):
        if value is not None:
            observations.append({"category": "valuation", "metric": key, "value": value,
                                 "interpretation": "Indicative historical-price multiple; not a fair-value estimate."})

    tech = {"status": "UNAVAILABLE", "timeframe": "1Day", "indicators": None,
            "opportunities": None, "warning": technical_error}
    if isinstance(technical, dict):
        tech = {"status": "AVAILABLE", "timeframe": technical.get("timeframe"),
                "indicators": technical.get("indicators"),
                "opportunities": technical.get("opportunities"),
                "warning": "Heuristic technical scores are not validated investment probabilities."}

    if blockers or not checks.get("ttm_financials_usable"):
        signal = "CAUTION"
        rationale = "Critical evidence checks are incomplete; review underlying data before interpretation."
    elif unresolved:
        signal = "NEUTRAL"
        rationale = "Arithmetic checks passed, but independent verification remains outstanding."
    else:
        # No automatic attractive rating without verified fair-value/peer framework.
        signal = "NEUTRAL"
        rationale = "No validated fair-value benchmark or forward-return model is available."

    return {
        "version": "0.9.14",
        "symbol": valuation.get("symbol"),
        "research_signal": signal,
        "signal_meaning": "Research triage only; not BUY, SELL, or HOLD advice.",
        "rationale": rationale,
        "financial_observations": observations,
        "technical_research": tech,
        "evidence_summary": {
            "status": gate.get("status", "MISSING"),
            "calculation_checks": checks,
            "blocking_issues": list(dict.fromkeys(blockers)),
            "unresolved_verification": unresolved,
            "source_warning_count": len(warnings),
            "source_warnings": warnings,
        },
        "research_gaps": list(dict.fromkeys(
            unresolved + (["technical_analysis_unavailable"] if technical is None else [])
            + ["independent_filing_validation", "consolidated_quote_validation",
               "peer_valuation_and_forward_assumptions_missing"])),
        "investment_score": None,
        "recommendation_eligible": False,
        "decision": "WAIT_FOR_RESEARCH",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "retrieved_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


@router.get("/intelligence")
async def research_intelligence(symbol: str = Query(..., min_length=1, max_length=15)):
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")
    # Valuation is mandatory; technical analysis is supplementary.
    valuation = await valuation_research(symbol=symbol)
    technical = None
    technical_error = None
    try:
        technical = await analyze_symbol(symbol=symbol, timeframe="1Day")
    except HTTPException as exc:
        technical_error = f"technical_provider_http_{exc.status_code}"
    return synthesize_research(valuation, technical, technical_error)
