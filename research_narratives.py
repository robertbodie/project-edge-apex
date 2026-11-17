"""EDGE Apex v0.9.18 — one valuation snapshot, technical evidence, SEC filing content.

Replace research_narratives.py with this file. Read-only; no orders or writes.
SEC submissions are historical filing events, NOT upcoming earnings or news.
"""
import datetime as dt
import re
from html.parser import HTMLParser

import httpx
from fastapi import APIRouter, HTTPException, Query
from company_research import SEC, _get, _headers
from market_data import bars
from technical_analysis import analyze_bars
from opportunity_scoring import score_opportunities
from research_intelligence import synthesize_research
from valuation_research import valuation_research
from filing_catalysts import extract_filing_catalysts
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
            try:
                async with client.stream("GET", url, headers=headers) as response:
                    if response.status_code != 200:
                        record["document_status"] = f"HTTP_{response.status_code}"
                    else:
                        content = bytearray()
                        too_large = False
                        async for chunk in response.aiter_bytes():
                            content.extend(chunk)
                            if len(content) > 1_000_000:
                                too_large = True
                                break
                        if too_large:
                            record["document_status"] = "DOCUMENT_TOO_LARGE"
                        else:
                            html = content.decode("utf-8", errors="replace")
                            parser = _VisibleText()
                            parser.feed(html)
                            text = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()
                            # SEC filing item metadata is authoritative for item labels;
                            # text inspection only confirms the fetched document is readable.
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
    content_events, content_status = [], "UNAVAILABLE"
    catalyst_evidence = {"version": "0.9.19", "status": "UNAVAILABLE", "events": []}
    cik = str(valuation.get("cik") or "")
    if cik.isdigit():
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
                submissions = await _get(client, f"{SEC}/submissions/CIK{int(cik):010d}.json", _headers())
            if isinstance(submissions, dict):
                events = _filing_events(submissions)
                events_status = "AVAILABLE" if events else "NO_RECENT_MATCHING_FILINGS"
                content_events = await _filing_content_evidence(submissions, cik)
                content_status = "AVAILABLE" if content_events else "NO_ELIGIBLE_RECENT_8K"
                catalyst_evidence = await extract_filing_catalysts(submissions, cik)
        except (HTTPException, ValueError, TypeError):
            events_status = "PROVIDER_UNAVAILABLE"

    interpretation = interpret_catalysts(catalyst_evidence)
    verification = verify_catalyst_evidence(catalyst_evidence, interpretation, valuation)
    quarterly_reconciliation = await reconcile_quarterly_financials(cik, catalyst_evidence)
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
    return narrative
