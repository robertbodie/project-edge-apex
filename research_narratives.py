"""EDGE Apex v1.2.2 — one valuation snapshot, technical evidence, SEC filing content.

Replace research_narratives.py with this file. Read-only; no orders or writes.
SEC submissions are historical filing events, NOT upcoming earnings or news.
"""
import datetime as dt
import re
import time
from html.parser import HTMLParser

import httpx
from fastapi import APIRouter, HTTPException, Query
from company_research import SEC, _get, _headers
from market_data import bars
from technical_analysis import analyze_bars
from opportunity_scoring import score_opportunities
from research_intelligence import synthesize_research
from valuation_research import _valuation_research
from filing_catalysts import extract_filing_catalysts, _fetch_bytes, MAX_BYTES
from catalyst_interpretation import interpret_catalysts
from catalyst_verification import verify_catalyst_evidence
from quarterly_reconciliation import reconcile_quarterly_financials
from cross_source_verification import cross_verify_events
from unified_research_evidence import build_unified_evidence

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
        "version": "0.9.24", "symbol": valuation.get("symbol"),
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




class _VisibleText(HTMLParser):
    """Extract visible text from bounded SEC HTML; never execute markup."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.hidden += 1
        elif tag in ("p", "div", "tr", "br", "h1", "h2", "h3"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.hidden:
            self.hidden -= 1
        elif tag in ("p", "div", "tr", "h1", "h2", "h3"):
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _safe_document_url(cik, accession, document):
    """Only construct SEC archive URLs from validated submission metadata."""
    if not str(cik).isdigit():
        return None
    if not isinstance(accession, str) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        return None
    if not isinstance(document, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", document):
        return None
    if ".." in document or not document.lower().endswith((".htm", ".html", ".txt")):
        return None
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"


def _event_type_from_items(items):
    """8-K items are SEC filing metadata, not sentiment or future predictions."""
    if "2.02" in items:
        return "REPORTED_RESULTS_DISCLOSURE"
    if "1.01" in items:
        return "MATERIAL_AGREEMENT_DISCLOSURE"
    if "5.02" in items:
        return "LEADERSHIP_OR_DIRECTOR_DISCLOSURE"
    if "8.01" in items:
        return "OTHER_EVENTS_DISCLOSURE"
    return "OTHER_8K_DISCLOSURE"


async def _filing_content_evidence(submissions, cik, max_filings=3):
    """Read up to 3 recent 8-K primary documents; fail closed on SEC errors.

    This confirms accessible filing content, NOT the truth of the disclosure,
    the nature of attached exhibits, or likely stock-price impact.
    """
    recent = ((submissions.get("filings") or {}).get("recent") or {})
    forms = recent.get("form") or []
    accessions = recent.get("accessionNumber") or []
    documents = recent.get("primaryDocument") or []
    dates = recent.get("filingDate") or []
    items_column = recent.get("items") or []
    today = dt.datetime.now(UTC).date()
    output = []
    headers = _headers()
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        for i, form in enumerate(forms):
            if form not in ("8-K", "8-K/A"):
                continue
            if len(output) >= max_filings:
                break
            if i >= min(len(accessions), len(documents), len(dates)):
                continue
            try:
                filed = dt.date.fromisoformat(dates[i])
                if not 0 <= (today - filed).days <= 180:
                    continue
            except (ValueError, TypeError):
                continue
            url = _safe_document_url(cik, accessions[i], documents[i])
            if url is None:
                continue
            raw_items = items_column[i] if i < len(items_column) else ""
            items = sorted(set(re.findall(r"(?<!\d)\d{1,2}\.\d{2}(?!\d)", raw_items if isinstance(raw_items, str) else "")))
            record = {
                "form": form, "filing_date": dates[i], "accession": accessions[i],
                "source_url": url, "sec_reported_items": items,
                "event_category": _event_type_from_items(items),
                "document_status": "UNAVAILABLE", "content_evidence": None,
                "market_impact": "UNKNOWN", "sentiment": "NOT_ASSESSED",
                "upcoming_earnings_date": None,
            }
            # Share the exact same bounded SEC archive cache key as filing_catalysts.
            # MAX_BYTES is intentionally identical to the exhibit extractor limit.
            try:
                content, fetch_status = await _fetch_bytes(client, url, headers, max_bytes=MAX_BYTES)
                if content is None:
                    record["document_status"] = (
                        "DOCUMENT_TOO_LARGE" if fetch_status == "TOO_LARGE"
                        else fetch_status if fetch_status.startswith("HTTP_")
                        else "PROVIDER_OR_PARSE_ERROR"
                    )
                else:
                    parser = _VisibleText()
                    parser.feed(content.decode("utf-8", errors="replace"))
                    text = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()
                    if len(text) >= 100:
                        record["document_status"] = "CONTENT_RETRIEVED"
                        record["content_evidence"] = {
                            "characters_extracted": len(text),
                            "item_heading_matches": sorted(set(re.findall(
                                r"\bItem\s+(\d{1,2}\.\d{2})\b", text, re.I
                            )))[:20],
                            "note": "Item codes from SEC submissions metadata; content retrieval is not exhibit analysis."
                        }
                    else:
                        record["document_status"] = "INSUFFICIENT_READABLE_TEXT"
            except (httpx.RequestError, UnicodeError, ValueError):
                record["document_status"] = "PROVIDER_OR_PARSE_ERROR"
            output.append(record)
    return output


@router.get("/narrative")
async def research_narrative(symbol: str = Query(..., min_length=1, max_length=15)):
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")
    started = dt.datetime.now(UTC)
    perf_start = time.perf_counter()
    stage_ms = {}
    # One 100-bar request supplies both technical analysis and valuation.
    # If technical history is unavailable, valuation retains its independent
    # 5-bar fallback so technical errors do not silently erase valuation.
    market_start = time.perf_counter()
    history = None
    history_error = None
    try:
        history = await bars(symbol=symbol, timeframe="1Day", limit=100, end=None)
    except (HTTPException, ValueError, KeyError, TypeError) as exc:
        history_error = exc
    stage_ms["market_data_shared"] = round((time.perf_counter() - market_start) * 1000, 1)

    valuation_start = time.perf_counter()
    valuation = await _valuation_research(symbol, market_snapshot=history)
    stage_ms["valuation"] = round((time.perf_counter() - valuation_start) * 1000, 1)

    tech_start = time.perf_counter()
    technical, candles, tech_error = None, None, None
    try:
        if history_error is not None:
            raise history_error
        candles = (history or {}).get("bars") or []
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

    # Same bar object is reused, but SEC and market data are not atomic.
    market = valuation.get("market_evidence") or {}
    price_stamp = market.get("timestamp")
    technical_stamp = candles[-1].get("timestamp") if candles else None
    same_session = bool(price_stamp and technical_stamp and price_stamp == technical_stamp)
    if not same_session:
        technical = None
        candles = None
        tech_error = "valuation_technical_price_session_mismatch_or_unavailable"

    stage_ms["technical"] = round((time.perf_counter() - tech_start) * 1000, 1)
    intelligence = synthesize_research(valuation, technical, tech_error, candles)
    narrative = compose_narrative(intelligence, valuation)

    events, events_status = [], "UNAVAILABLE"
    content_events, content_status = [], "UNAVAILABLE"
    catalyst_evidence = {"version": "0.9.19", "status": "UNAVAILABLE", "events": []}
    cik = str(valuation.get("cik") or "")
    filings_start = time.perf_counter()
    if cik.isdigit():
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
                submissions = await _get(client, f"{SEC}/submissions/CIK{int(cik):010d}.json", _headers())
            if isinstance(submissions, dict):
                events = _filing_events(submissions)
                events_status = "AVAILABLE" if events else "NO_RECENT_MATCHING_FILINGS"
                content_start = time.perf_counter()
                content_events = await _filing_content_evidence(submissions, cik)
                stage_ms["filing_content"] = round((time.perf_counter() - content_start) * 1000, 1)
                content_status = "AVAILABLE" if content_events else "NO_ELIGIBLE_RECENT_8K"
                catalyst_start = time.perf_counter()
                catalyst_evidence = await extract_filing_catalysts(submissions, cik)
                stage_ms["filing_catalysts"] = round((time.perf_counter() - catalyst_start) * 1000, 1)
        except (HTTPException, ValueError, TypeError):
            events_status = "PROVIDER_UNAVAILABLE"

    stage_ms["filings_total"] = round((time.perf_counter() - filings_start) * 1000, 1)
    interpretation = interpret_catalysts(catalyst_evidence)
    verification = verify_catalyst_evidence(catalyst_evidence, interpretation, valuation)
    reconcile_start = time.perf_counter()
    quarterly_reconciliation = await reconcile_quarterly_financials(cik, catalyst_evidence)
    stage_ms["quarterly_reconciliation"] = round((time.perf_counter() - reconcile_start) * 1000, 1)
    cross_source = cross_verify_events(catalyst_evidence, interpretation, verification, quarterly_reconciliation)
    # Avoid stale false flags: the original provenance verifier does not perform
    # quarterly reconciliation, while the dedicated module may have done so.
    verification["quarterly_reconciliation_delegated"] = True
    verification["quarterly_reconciliation_reference"] = "quarterly_reconciliation"
    verification["financial_claims_reconciled"] = None
    for _event in verification.get("events", []):
        if isinstance(_event, dict):
            _event["financial_reconciliation"] = {"status": "SEE_QUARTERLY_RECONCILIATION", "reason": "Dedicated period-matched reconciliation is authoritative for this field."}
    narrative.update({
        "cross_source_verification": cross_source,
        "snapshot": {"started_at_utc": started.isoformat(),
                     "completed_at_utc": dt.datetime.now(UTC).isoformat(),
                     "valuation_research_calls": 1,
                     "technical_daily_bar_session_matches_valuation": same_session,
                     "same_atomic_provider_snapshot": False},
        "filing_catalyst_evidence": catalyst_evidence,
        "catalyst_interpretation": interpretation,
        "catalyst_verification": verification,
        "quarterly_reconciliation": quarterly_reconciliation,
        "filing_content_intelligence": {"source": "SEC_EDGAR_ARCHIVES_AND_SUBMISSIONS",
            "status": content_status, "events": content_events,
            "note": "SEC item codes are disclosure categories, not earnings surprises, stock-price catalysts, or predictions. Separate exhibit extraction and verification sections report their own limitations."},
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
            "Up to three 8-Ks and selected exhibits are inspected; excerpts are not complete filing summaries.",
            "Catalyst interpretation quotes source excerpts only; no independent corroboration or investment conclusion.",
            "Cross-source verification is a provenance alignment gate; no external event source has been queried.",
            "Financial data, share-class coverage and corporate actions remain independently unverified.",
        ],
    })
    narrative["unified_research_evidence"] = build_unified_evidence(
        narrative, valuation, intelligence, catalyst_evidence, interpretation,
        verification, quarterly_reconciliation, cross_source
    )
    narrative["version"] = "0.9.26"
    stage_ms["narrative_total"] = round((time.perf_counter() - perf_start) * 1000, 1)
    narrative["performance_diagnostics"] = {"version": "1.2.3", "stage_ms": stage_ms, "timings_are_server_elapsed_not_provider_latency": True}
    return narrative

# --- EDGE Apex v1.0.0: deterministic analyst prototype ---
# This route reuses the v0.9.26 pipeline; no duplicate valuation or SEC fetch.
# It is intentionally NOT an LLM-generated investment recommendation.

def _analyst_dict(value):
    return value if isinstance(value, dict) else {}


def _analyst_num(value):
    import math
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _analyst_observation(title, text, paths, limitation):
    return {"title": title, "observation": text, "evidence_paths": paths,
            "limitation": limitation, "source_status": "ISSUER_OR_PROVIDER_REPORTED_NOT_INDEPENDENTLY_VERIFIED"}


def build_analyst_report(snapshot):
    """Pure, testable report composer from one already-fetched narrative response."""
    snapshot = _analyst_dict(snapshot)
    evidence = _analyst_dict(snapshot.get("evidence"))
    ttm = _analyst_dict(evidence.get("ttm_financial_evidence"))
    cash = _analyst_dict(evidence.get("ttm_cash_flow_evidence"))
    multiples = _analyst_dict(evidence.get("indicative_valuation"))
    market = _analyst_dict(evidence.get("market_evidence"))
    tech = _analyst_dict(evidence.get("technical_confirmation"))
    unified = _analyst_dict(snapshot.get("unified_research_evidence"))
    reconciliation = _analyst_dict(snapshot.get("quarterly_reconciliation"))
    cross = _analyst_dict(snapshot.get("cross_source_verification"))
    quality = _analyst_dict(evidence.get("evidence_quality_gate"))
    rev = _analyst_num(_analyst_dict(ttm.get("revenue")).get("value"))
    net = _analyst_num(_analyst_dict(ttm.get("net_income")).get("value"))
    fcf = _analyst_num(cash.get("free_cash_flow_usd"))
    margin = round(net / rev * 100, 2) if rev is not None and rev > 0 and net is not None else None
    bull, bear, valuation, technical = [], [], [], []
    if margin is not None:
        (bull if margin > 0 else bear).append(_analyst_observation(
            "TTM profitability", f"Calculated trailing net margin: {margin:.2f}%.",
            ["evidence.ttm_financial_evidence.revenue.value", "evidence.ttm_financial_evidence.net_income.value"],
            "Issuer XBRL-derived figures; no independent audit or restatement review performed."))
    if fcf is not None:
        (bull if fcf > 0 else bear).append(_analyst_observation(
            "Cash generation", f"Calculated trailing free cash flow: ${fcf/1e9:,.2f} billion.",
            ["evidence.ttm_cash_flow_evidence.free_cash_flow_usd"],
            "Free cash flow depends on the selected capital-expenditure definition."))
    for key, name, suffix in (("ttm_price_to_earnings", "TTM P/E", "x"),
                              ("ttm_price_to_sales", "TTM P/S", "x"),
                              ("ttm_fcf_yield_percent", "TTM free-cash-flow yield", "%")):
        value = _analyst_num(multiples.get(key))
        if value is not None:
            valuation.append(_analyst_observation(name, f"Indicative {name}: {value:.2f}{suffix}.",
                ["evidence.indicative_valuation." + key],
                "Based on historical IEX reference pricing and issuer-derived inputs; not a fair-value estimate."))
    state = tech.get("confirmation_state")
    if isinstance(state, str) and state:
        technical.append(_analyst_observation("Price-action confirmation", f"Daily technical state: {state}.",
            ["evidence.technical_confirmation.confirmation_state", "evidence.technical_confirmation.criteria"],
            "Rule-based condition only; not a forecast, win probability or trade entry instruction."))
    gaps = [x for x in unified.get("missing_evidence", []) if isinstance(x, str)] if isinstance(unified.get("missing_evidence"), list) else []
    if not gaps:
        gaps = [x for x in snapshot.get("missing_evidence", []) if isinstance(x, str)] if isinstance(snapshot.get("missing_evidence"), list) else []
    for required in ("independent_corporate_event_corroboration_missing", "fair_value_model_missing"):
        if required not in gaps:
            gaps.append(required)
    reconciliation_status = reconciliation.get("overall_status") or reconciliation.get("status") or "UNAVAILABLE"
    return {
        "version": "1.0.0", "report_type": "DETERMINISTIC_EVIDENCE_GROUNDED_ANALYST_PROTOTYPE",
        "symbol": snapshot.get("symbol"),
        "headline": "Research evidence assembled; independent verification and fair-value analysis remain incomplete.",
        "executive_assessment": {
            "research_stance": "INSUFFICIENT_VERIFIED_EVIDENCE",
            "investment_action": "NO_BUY_HOLD_SELL_RECOMMENDATION",
            "decision": "WAIT_FOR_RESEARCH",
            "reason": "Indicative financial and technical observations are available, but price, event and valuation evidence is not independently complete."},
        "financial_health": {"ttm_revenue_usd": rev, "ttm_net_income_usd": net,
                             "ttm_net_margin_percent": margin, "ttm_free_cash_flow_usd": fcf,
                             "observations": [x for x in bull + bear if x["title"] in ("TTM profitability", "Cash generation")]},
        "bull_case": bull, "bear_case": bear,
        "valuation_context": {"observations": valuation, "fair_value_usd": None, "margin_of_safety_percent": None},
        "technical_context": {"observations": technical, "confirmation_state": state or "UNAVAILABLE",
                              "entry_price": None, "stop_loss": None},
        "corporate_catalysts": {"status": "UNVERIFIED_FOR_INVESTMENT_DECISIONS",
            "filings_inspected": unified.get("filings_inspected"),
            "external_sources_checked": cross.get("external_sources_checked", 0),
            "independent_corroboration_performed": bool(cross.get("independent_corroboration_performed")),
            "note": "Issuer filing excerpts are not independently corroborated news; no material-event conclusions inferred."},
        "financial_reconciliation": {"status": reconciliation_status,
            "note": "Issuer exhibit versus issuer XBRL consistency is not independent financial verification."},
        "evidence_quality": {"status": quality.get("status") or "UNAVAILABLE",
            "missing_evidence": list(dict.fromkeys(gaps)),
            "unified_evidence_status": unified.get("status"),
            "market_reference_timestamp": market.get("timestamp"),
            "data_is_atomic": False},
        "source_paths": {"unified_manifest": "unified_research_evidence",
                         "original_research": "/api/research/narrative?symbol=" + str(snapshot.get("symbol") or ""),
                         "sec_filing_events": "filing_events.events",
                         "sec_exhibit_evidence": "filing_catalyst_evidence.events"},
        "ai_model_used": False, "investment_score": None,
        "recommendation_eligible": False, "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
        "disclaimer": "Research prototype, not financial advice. No automated trading or portfolio actions."}


@router.get("/analyst", tags=["edge-ai-analyst"])
async def edge_analyst(symbol: str = Query(..., min_length=1, max_length=15)):
    """First Stage 2 endpoint. Reuses one existing narrative request internally."""
    snapshot = await research_narrative(symbol=symbol)
    return build_analyst_report(snapshot)

# --- EDGE Apex v1.1: optional generative research analyst ---
from edge_ai_analyst import generate_ai_report

@router.get('/analyst/ai', tags=['edge-ai-analyst'])
async def edge_ai_analyst(symbol: str = Query(..., min_length=1, max_length=15)):
    """Read-only generative research, based on the existing deterministic report."""
    request_start = time.perf_counter()
    snapshot = await research_narrative(symbol=symbol)
    baseline = build_analyst_report(snapshot)
    ai_start = time.perf_counter()
    result = await generate_ai_report(baseline)
    if isinstance(result, dict):
        result["performance_diagnostics"] = {
            "version": "1.2.3",
            "stage_ms": {**(snapshot.get("performance_diagnostics", {}).get("stage_ms", {})),
                         "ai_generation_total": round((time.perf_counter() - ai_start) * 1000, 1),
                         "request_total": round((time.perf_counter() - request_start) * 1000, 1)},
            "provider_attempt_details": "See existing provider_attempts; individual validation timings not instrumented",
        }
    return result


# --- EDGE Apex v1.1.1: Gemini model discovery (read-only diagnostics) ---
@router.get('/analyst/ai/models', tags=['edge-ai-analyst'])
async def edge_gemini_models():
    """List models available to the configured Gemini API key; never expose credentials."""
    import os
    import re

    key = os.getenv('GEMINI_API_KEY', '').strip()
    configured = os.getenv('EDGE_AI_MODEL', '').strip()
    effective = configured or 'gemini-2.5-flash'
    result = {
        'version': '1.1.1',
        'gemini_key_configured': bool(key),
        'edge_ai_model_configured': bool(configured),
        'configured_model': configured or None,
        'effective_model': effective,
        'models': [],
        'read_only': True,
        'trading_enabled': False,
        'autopilot_enabled': False,
    }
    if not key:
        return {**result, 'status': 'AI_NOT_CONFIGURED'}
    try:
        # One request; no pagination or repeated calls, to bound diagnostics.
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as client:
            response = await client.get(
                'https://generativelanguage.googleapis.com/v1beta/models',
                headers={'x-goog-api-key': key},
                params={'pageSize': 100},
            )
        if response.status_code != 200:
            # Do not echo provider error bodies: they can contain project details.
            return {**result, 'status': 'PROVIDER_HTTP_ERROR',
                    'provider_http_status': response.status_code}
        payload = response.json()
        models = payload.get('models', [])
        if not isinstance(models, list):
            return {**result, 'status': 'UNEXPECTED_PROVIDER_RESPONSE'}
        for item in models:
            if not isinstance(item, dict):
                continue
            name = item.get('name')
            methods = item.get('supportedGenerationMethods', [])
            if not isinstance(name, str) or not re.fullmatch(r'models/[a-zA-Z0-9._-]{2,100}', name):
                continue
            if not isinstance(methods, list):
                methods = []
            result['models'].append({
                'name': name,
                'generate_content_supported': 'generateContent' in methods,
            })
        result['configured_model_listed'] = any(
            m['name'] == 'models/' + effective for m in result['models'])
        result['configured_model_supports_generate_content'] = any(
            m['name'] == 'models/' + effective and m['generate_content_supported']
            for m in result['models'])
        result['more_models_available'] = bool(payload.get('nextPageToken'))
        result['status'] = 'OK'
        return result
    except (httpx.HTTPError, ValueError, TypeError):
        return {**result, 'status': 'MODEL_DISCOVERY_FAILED'}


