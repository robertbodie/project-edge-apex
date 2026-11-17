"""EDGE Apex v0.9.16 — source-linked, deterministic research narratives.

No generative model, news retrieval, forecasts, orders, or investment advice.
Every factual narrative item includes paths into the accompanying evidence.
"""
import datetime as dt
import math
import re
from fastapi import APIRouter, HTTPException, Query
from research_intelligence import research_intelligence
from valuation_research import valuation_research

router = APIRouter(prefix="/api/research", tags=["research-narratives"])


def _num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def _claim(kind, text, paths, *, caveat=None):
    return {"type": kind, "text": text, "evidence_paths": paths, "caveat": caveat}


def compose_narrative(intelligence, valuation):
    """Pure function; accepts API responses, never invents missing evidence."""
    symbol = str(valuation.get("symbol") or intelligence.get("symbol") or "").upper()
    metrics = valuation.get("indicative_valuation") or {}
    ttm = valuation.get("ttm_financial_evidence") or {}
    market = valuation.get("market_evidence") or {}
    gate = valuation.get("evidence_quality_gate") or {}
    technical = intelligence.get("technical_confirmation") or {}
    observations = intelligence.get("financial_observations") or []
    bullish, bearish, confirmation, gaps = [], [], [], []

    rev = _num((ttm.get("revenue") or {}).get("value"))
    income = _num((ttm.get("net_income") or {}).get("value"))
    if rev is not None and rev > 0 and income is not None:
        margin = 100 * income / rev
        if margin > 0:
            bullish.append(_claim("reported_profitability", f"TTM net income is positive; net margin is approximately {margin:.2f}%.",
                ["ttm_financial_evidence.revenue.value", "ttm_financial_evidence.net_income.value"],
                caveat="Accounting profitability does not establish future growth or fair value."))
        else:
            bearish.append(_claim("reported_profitability", f"TTM net margin is approximately {margin:.2f}%.",
                ["ttm_financial_evidence.revenue.value", "ttm_financial_evidence.net_income.value"]))
    else:
        gaps.append("comparable_ttm_revenue_and_net_income_missing")

    fcf = _num((valuation.get("ttm_cash_flow_evidence") or {}).get("free_cash_flow_usd"))
    if fcf is not None:
        target = bullish if fcf > 0 else bearish
        target.append(_claim("reported_cash_flow", f"Calculated TTM free cash flow is {'positive' if fcf > 0 else 'nonpositive'} (${fcf/1e9:,.2f}B).",
            ["ttm_cash_flow_evidence.free_cash_flow_usd"],
            caveat="SEC-derived YTD arithmetic and capex definition are not independently verified."))
    else:
        gaps.append("comparable_ttm_free_cash_flow_missing")

    pe = _num(metrics.get("ttm_price_to_earnings"))
    ps = _num(metrics.get("ttm_price_to_sales"))
    yield_pct = _num(metrics.get("ttm_fcf_yield_percent"))
    if pe is not None or ps is not None or yield_pct is not None:
        parts = []
        paths = []
        for value, label, path, unit in (
            (pe, "TTM P/E", "ttm_price_to_earnings", "x"),
            (ps, "TTM P/S", "ttm_price_to_sales", "x"),
            (yield_pct, "TTM FCF yield", "ttm_fcf_yield_percent", "%"),
        ):
            if value is not None:
                parts.append(f"{label} {value:.2f}{unit}")
                paths.append("indicative_valuation." + path)
        bearish.append(_claim("valuation_uncertainty", "Indicative historical-price valuation: " + "; ".join(parts) + ". Fair value cannot be determined from these multiples alone.",
            paths, caveat="Price is an IEX daily-bar close, not a consolidated live quote; multiples are not forecasts."))
    else:
        gaps.append("ttm_valuation_multiples_missing")

    state = technical.get("confirmation_state")
    if state == "EARLY_PRICE_CONFIRMATION":
        confirmation.append(_claim("technical_observation", "Daily price action meets the defined early-confirmation rule, but the reversal is not independently established.",
            ["technical_confirmation.confirmation_state", "technical_confirmation.criteria"]))
    elif state == "DOWNSIDE_CONTINUATION_RISK":
        bearish.append(_claim("technical_observation", "The latest daily candle meets the defined downside-continuation risk rule.",
            ["technical_confirmation.confirmation_state", "technical_confirmation.criteria"]))
    elif state == "UNCONFIRMED_SETUP":
        confirmation.append(_claim("technical_observation", "No qualifying early reversal confirmation is present under the current daily-price rules.",
            ["technical_confirmation.confirmation_state", "technical_confirmation.criteria"]))
    else:
        gaps.append("technical_confirmation_unavailable")

    blockers = gate.get("blocking_issues") or []
    unresolved = gate.get("unresolved_verification") or []
    for item in blockers + unresolved:
        if isinstance(item, str) and item:
            gaps.append(item)
    gaps.extend(["independently_verified_news_and_catalysts_missing",
                 "forward_earnings_and_consensus_estimates_missing",
                 "fair_value_model_and_scenario_assumptions_missing"])
    gaps = list(dict.fromkeys(gaps))

    return {
        "version": "0.9.16", "symbol": symbol,
        "narrative_type": "DETERMINISTIC_EVIDENCE_SUMMARY_NOT_GENERATIVE_AI",
        "research_signal": intelligence.get("research_signal"),
        "bull_case_observations": bullish,
        "bear_case_and_valuation_risks": bearish,
        "technical_confirmation_requirements": confirmation,
        "missing_evidence": gaps,
        "evidence_quality_status": gate.get("status", "MISSING"),
        "evidence_path_root": "evidence",
        "limitations": [
            "Each evidence path points to the accompanying raw API evidence, not an independently checked filing.",
            "The bull/bear grouping is descriptive, not a recommendation or probability.",
            "No news, future catalysts, analyst estimates, or price targets were retrieved or inferred.",
            "Source warnings and verification blockers remain applicable to all calculations.",
        ],
        "investment_score": None, "recommendation_eligible": False,
        "decision": "WAIT_FOR_RESEARCH", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
    }


@router.get("/narrative")
async def research_narrative(symbol: str = Query(..., min_length=1, max_length=15)):
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")
    # Reuse existing authenticated research logic, with no writes or orders.
    # These independent calls may reflect different market snapshots; report that limitation.
    intelligence = await research_intelligence(symbol=symbol)
    valuation = await valuation_research(symbol=symbol)
    narrative = compose_narrative(intelligence, valuation)
    narrative["retrieved_at_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
    narrative["limitations"].append("Intelligence and valuation were fetched separately and may not share the same price snapshot.")
    narrative["evidence"] = {
        "ttm_financial_evidence": valuation.get("ttm_financial_evidence"),
        "ttm_cash_flow_evidence": valuation.get("ttm_cash_flow_evidence"),
        "indicative_valuation": valuation.get("indicative_valuation"),
        "market_evidence": valuation.get("market_evidence"),
        "evidence_quality_gate": valuation.get("evidence_quality_gate"),
        "technical_confirmation": intelligence.get("technical_confirmation"),
    }
    return narrative
