"""Paper-only multi-factor context filter for confirmed technical breakout signals.

No illegal/nonpublic insider information and no model-driven trade authority.
News headlines are unverified claims. The rules are conservative experimental
risk filters, NOT a validated alpha signal or guarantee of improved returns.
"""
import asyncio
import logging
import re
from datetime import datetime, timezone, timedelta

from sentinel_evidence_enrichment import enrich_fundamentals, enrich_stock_news
from sentinel_stocks import enrich_candidates
from sentinel_form4_fetch import enrich_insider_transactions

log = logging.getLogger("edge-apex.context-policy")
ETFS = frozenset(("SPY", "QQQ", "IWM"))
# Unverified headline references result in a paper-only hold for manual review,
# not an assertion that the event is real.
URGENT_TERMS = re.compile(
    r"\b(?:bankruptcy|chapter\s+11|delist(?:ing|ed)?|going\s+concern|"
    r"accounting\s+fraud|sec\s+investigation|trading\s+halt)\b", re.I
)


def _metric(value):
    return value if type(value) in (int, float) and -1e15 < value < 1e15 else None


def assess_context(candidate, *, now=None):
    """Produce an auditable ranking/veto from only source-attributed evidence."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone aware")
    if not isinstance(candidate, dict) or not isinstance(candidate.get("symbol"), str):
        raise ValueError("Invalid candidate")
    symbol = candidate["symbol"].upper()
    fund = candidate.get("fundamental_evidence") or {}
    insider = candidate.get("insider_intelligence") or {}
    news = candidate.get("news_evidence") or {}
    if not all(isinstance(x, dict) for x in (fund, insider, news)):
        raise ValueError("Invalid evidence")
    reasons = []
    notes = []
    score = 0
    if news.get("status") not in ("headlines_found", "no_recent_headlines"):
        reasons.append("news_coverage_unavailable")
    for article in (news.get("headlines") or [])[:8]:
        if not isinstance(article, dict):
            continue
        headline = article.get("headline")
        stamp = article.get("published_at")
        try:
            when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            age = now - when
            fresh = when.tzinfo is not None and timedelta(0) <= age <= timedelta(hours=24)
        except (TypeError, AttributeError, ValueError):
            fresh = False
        if fresh and isinstance(headline, str) and URGENT_TERMS.search(headline):
            reasons.append("unverified_major_news_event_requires_review")
            break
    if symbol not in ETFS:
        if fund.get("status") not in ("reported", "reported_with_warnings"):
            reasons.append("fundamentals_unavailable")
        else:
            metrics = fund.get("metrics") or {}
            if isinstance(metrics, dict):
                margin = _metric(metrics.get("quarterly_net_profit_margin"))
                leverage = _metric(metrics.get("liabilities_to_assets"))
                if margin is not None:
                    if margin > 0:
                        score += 1
                        notes.append("positive_reported_quarterly_margin")
                    elif margin < -.20:
                        reasons.append("severely_negative_quarterly_margin")
                    elif margin < 0:
                        notes.append("negative_reported_quarterly_margin")
                if leverage is not None:
                    if 0 <= leverage <= .6:
                        score += 1
                        notes.append("moderate_reported_liabilities_to_assets")
                    elif leverage > 1:
                        notes.append("liabilities_exceed_assets_review")
            if fund.get("status") == "reported_with_warnings":
                notes.append("fundamental_data_quality_warnings")
        for transaction in (insider.get("verified_transactions") or [])[:30]:
            if not isinstance(transaction, dict):
                continue
            if transaction.get("direction") != "open_market_purchase":
                continue
            try:
                bought = datetime.fromisoformat(transaction["transaction_date"])
                if bought.tzinfo is None:
                    bought = bought.replace(tzinfo=timezone.utc)
                days = now - bought
                if timedelta(0) <= days <= timedelta(days=90):
                    score += 1
                    notes.append("reported_recent_open_market_insider_purchase")
                    break
            except (KeyError, TypeError, ValueError):
                continue
    else:
        notes.append("etf_fundamentals_and_company_insider_data_not_applicable")
    return {
        "symbol": symbol,
        "eligible": not reasons,
        "ranking_points": score,
        "block_reasons": list(dict.fromkeys(reasons)),
        "context_notes": notes,
        "source_status": {
            "fundamentals": fund.get("status", "not_available"),
            "news": news.get("status", "not_available"),
            "insider": insider.get("status", "not_available"),
        },
        "policy": "EXPERIMENTAL_PAPER_RISK_FILTER_NOT_VALIDATED",
        "source_evidence_not_directional_prediction": True,
    }


async def retrieve_context(symbol, *, now=None, news_enricher=enrich_stock_news,
                           fundamental_enricher=enrich_fundamentals,
                           filing_enricher=enrich_candidates,
                           insider_enricher=enrich_insider_transactions):
    """Fetch public evidence only when an actual breakout requires a decision.

    A bounded timeout and explicit source statuses prevent silence about gaps.
    """
    now = now or datetime.now(timezone.utc)
    candidate = {"symbol": symbol}
    payload = {"candidates": [candidate]}
    try:
        payload = await asyncio.wait_for(news_enricher(payload, max_candidates=1), timeout=20)
        if symbol not in ETFS:
            payload = await asyncio.wait_for(fundamental_enricher(payload, max_candidates=1), timeout=30)
            payload = await asyncio.wait_for(filing_enricher(payload, max_lookups=1), timeout=18)
            payload = await asyncio.wait_for(insider_enricher(payload, max_candidates=1, max_filings=1), timeout=18)
        candidate = payload["candidates"][0]
    except Exception as exc:
        log.warning("Paper context collection unavailable for %s (%s)", symbol, type(exc).__name__)
        candidate = {"symbol": symbol,
                     "news_evidence": {"status": "unavailable"},
                     "fundamental_evidence": {"status": "unavailable"},
                     "insider_intelligence": {"status": "unavailable"}}
    return assess_context(candidate, now=now)
