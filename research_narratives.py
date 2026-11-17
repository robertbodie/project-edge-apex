"""EDGE Apex v0.9.17 — one valuation snapshot, technical evidence, SEC filing events.

Replace research_narratives.py with this file. Read-only; no orders or writes.
SEC submissions are historical filing events, NOT upcoming earnings or news.
"""
import datetime as dt
import re

import httpx
from fastapi import APIRouter, HTTPException, Query
from company_research import SEC, _get, _headers
from market_data import bars
from technical_analysis import analyze_bars
from opportunity_scoring import score_opportunities
from research_intelligence import synthesize_research
from valuation_research import valuation_research

# Preserve the existing v0.9.16 pure narrative composer without a second
# valuation request. This import is resolved below in this replacement file.
router = APIRouter(prefix="/api/research", tags=["research-narratives"])
UTC = dt.timezone.utc


def _finite(x):
    import math
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _claim(kind, message, paths, caveat=None):
    return {"type": kind, "text": message, "evidence_paths": paths, "caveat": caveat}


def compose_narrative(intelligence, valuation):
    """Evidence-linked deterministic summary, without invented catalysts."""
    metrics = valuation.get("indicative_valuation") or {}
    ttm = valuation.get("ttm_financial_evidence") or {}
    cashflow = valuation.get("ttm_cash_flow_evidence") or {}
    gate = valuation.get("evidence_quality_gate") or {}
    confirmation = intelligence.get("technical_confirmation") or {}
    bull, bear, technical, gaps = [], [], [], []
    rev = (ttm.get("revenue") or {}).get("value")
    income = (ttm.get("net_income") or {}).get("value")
    if _finite(rev) and rev > 0 and _finite(income):
        margin = 100 * income / rev
        section = bull if margin > 0 else bear
        section.append(_claim("profitability", f"Calculated TTM net margin: {margin:.2f}%.",
                              ["ttm_financial_evidence.revenue.value", "ttm_financial_evidence.net_income.value"],
                              "SEC-derived inputs are not independently validated."))
    else:
        gaps.append("comparable_ttm_profitability_unavailable")
    fcf = cashflow.get("free_cash_flow_usd")
    if _finite(fcf):
        section = bull if fcf > 0 else bear
        section.append(_claim("cash_flow", f"Calculated TTM free cash flow: ${fcf/1e9:,.2f}B.",
                              ["ttm_cash_flow_evidence.free_cash_flow_usd"],
                              "Capex concepts and restatements need independent verification."))
    else:
        gaps.append("comparable_ttm_free_cash_flow_unavailable")
    parts, paths = [], []
    for key, label, suffix in (("ttm_price_to_earnings", "P/E", "x"),
                               ("ttm_price_to_sales", "P/S", "x"),
                               ("ttm_fcf_yield_percent", "FCF yield", "%")):
        val = metrics.get(key)
        if _finite(val):
            parts.append(f"{label} {val:.2f}{suffix}")
            paths.append("indicative_valuation." + key)
    if parts:
        bear.append(_claim("valuation_uncertainty", "Indicative multiples: " + "; ".join(parts) + ".",
                           paths, "Historical IEX close; multiples alone cannot establish fair value."))
    else:
        gaps.append("ttm_valuation_unavailable")
    state = confirmation.get("confirmation_state")
    if state:
        technical.append(_claim("price_action", f"Rule-based daily technical state: {state}.",
                                ["technical_confirmation.confirmation_state", "technical_confirmation.criteria"],
                                "Not a probability of success or a trading signal."))
    else:
        gaps.append("technical_confirmation_unavailable")
    gaps += list(gate.get("blocking_issues") or []) + list(gate.get("unresolved_verification") or [])
    gaps += ["independently_verified_news_and_catalysts_missing",
             "forward_earnings_and_consensus_estimates_missing",
             "fair_value_model_missing"]
    return {
        "version": "0.9.17", "symbol": valuation.get("symbol"),
        "narrative_type": "DETERMINISTIC_EVIDENCE_SUMMARY_NOT_GENERATIVE_AI",
        "research_signal": intelligence.get("research_signal"),
        "bull_case_observations": bull, "bear_case_and_valuation_risks": bear,
        "technical_confirmation_requirements": technical,
        "missing_evidence": list(dict.fromkeys(x for x in gaps if isinstance(x, str) and x)),
        "evidence_quality_status": gate.get("status", "MISSING"),
        "evidence_path_root": "evidence", "investment_score": None,
        "recommendation_eligible": False, "decision": "WAIT_FOR_RESEARCH",
        "read_only": True, "trading_enabled": False, "autopilot_enabled": False,
    }


def _filing_events(submissions, limit=10):
    """Read only the SEC submissions 'recent' table; no event-date inference."""
    recent = ((submissions.get("filings") or {}).get("recent") or {})
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    accession = recent.get("accessionNumber") or []
    primary = recent.get("primaryDocument") or []
    accepted = recent.get("acceptanceDateTime") or []
    events = []
    today = dt.datetime.now(UTC).date()
    for i, form in enumerate(forms):
        if form not in ("8-K", "10-Q", "10-K", "8-K/A", "10-Q/A", "10-K/A"):
            continue
        if i >= len(dates) or i >= len(accession):
            continue
        try:
            filed = dt.date.fromisoformat(dates[i])
            if filed > today or (today - filed).days > 365:
                continue
        except (ValueError, TypeError):
            continue
        accn = accession[i]
        if not isinstance(accn, str) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accn):
            continue
        events.append({"type": "SEC_FILING", "form": form, "filing_date": dates[i],
                       "accession": accn,
                       "accepted_at": accepted[i] if i < len(accepted) else None,
                       "description": "Filing submitted; contents and market impact not analyzed."})
        if len(events) >= limit:
            break
    return events


@router.get("/narrative")
async def research_narrative(symbol: str = Query(..., min_length=1, max_length=15)):
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")
    started = dt.datetime.now(UTC)
    # Exactly one valuation-research call per narrative request.
    valuation = await valuation_research(symbol=symbol)
    technical, candles, tech_error = None, None, None
    try:
        history = await bars(symbol=symbol, timeframe="1Day", limit=100, end=None)
        candles = history.get("bars") or []
        if len(candles) < 51:
            tech_error = "insufficient_daily_candles"
            candles = None
        else:
            stamp = dt.datetime.fromisoformat(candles[-1]["timestamp"].replace("Z", "+00:00"))
            if not (dt.timedelta(0) <= dt.datetime.now(UTC) - stamp <= dt.timedelta(days=7)):
                tech_error = "stale_technical_candles"
                candles = None
            else:
                indicators = analyze_bars(candles)
                technical = {"timeframe": "1Day", "indicators": indicators,
                             "opportunities": score_opportunities(indicators)}
    except (HTTPException, ValueError, KeyError, TypeError) as exc:
        tech_error = f"technical_unavailable_{exc.status_code}" if isinstance(exc, HTTPException) else "technical_calculation_unavailable"
        candles = None

    # The valuation endpoint retrieves its own price bar. Do not assert a
    # shared market snapshot unless the two latest bar timestamps match.
    market = valuation.get("market_evidence") or {}
    price_stamp = market.get("timestamp")
    technical_stamp = candles[-1].get("timestamp") if candles else None
    same_session = bool(price_stamp and technical_stamp and price_stamp == technical_stamp)
    if not same_session:
        technical = None
        candles = None
        tech_error = "valuation_technical_price_session_mismatch_or_unavailable"

    intelligence = synthesize_research(valuation, technical, tech_error, candles)
    narrative = compose_narrative(intelligence, valuation)

    events, events_status = [], "UNAVAILABLE"
    cik = str(valuation.get("cik") or "")
    if cik.isdigit():
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
                submissions = await _get(client, f"{SEC}/submissions/CIK{int(cik):010d}.json", _headers())
            if isinstance(submissions, dict):
                events = _filing_events(submissions)
                events_status = "AVAILABLE" if events else "NO_RECENT_MATCHING_FILINGS"
        except (HTTPException, ValueError, TypeError):
            events_status = "PROVIDER_UNAVAILABLE"

    narrative.update({
        "snapshot": {"started_at_utc": started.isoformat(),
                     "completed_at_utc": dt.datetime.now(UTC).isoformat(),
                     "valuation_research_calls": 1,
                     "technical_daily_bar_session_matches_valuation": same_session,
                     "same_atomic_provider_snapshot": False},
        "filing_events": {"source": "SEC_EDGAR_SUBMISSIONS", "status": events_status,
                          "events": events, "upcoming_earnings_date": None,
                          "verified_news": [], "forward_catalysts": [],
                          "note": "Historical filing metadata only. An 8-K is not automatically an earnings announcement."},
        "evidence": {
            "ttm_financial_evidence": valuation.get("ttm_financial_evidence"),
            "ttm_cash_flow_evidence": valuation.get("ttm_cash_flow_evidence"),
            "indicative_valuation": valuation.get("indicative_valuation"),
            "market_evidence": valuation.get("market_evidence"),
            "evidence_quality_gate": valuation.get("evidence_quality_gate"),
            "technical_confirmation": intelligence.get("technical_confirmation"),
        },
        "limitations": [
            "Valuation is fetched once, but its underlying SEC and Alpaca requests are not atomic.",
            "Technical candles are fetched separately; same session does not guarantee identical price snapshots.",
            "SEC submissions are filing events, not verified news summaries or future earnings dates.",
            "Financial data, share-class coverage and corporate actions remain independently unverified.",
        ],
    })
    return narrative
