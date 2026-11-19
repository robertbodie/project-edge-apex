"""Bounded public fundamental and Alpaca news enrichment for scheduled Sentinel research.

Reports source availability explicitly; no news sentiment, inside information,
trade recommendation, or change to the paper execution gates.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
import math
import re
from urllib.parse import urlparse

import httpx

from alpaca_paper_broker import paper_credentials
from company_research import fundamentals_analysis

log = logging.getLogger("edge-apex.sentinel-evidence")
NEWS_ENDPOINT = "https://data.alpaca.markets/v1beta1/news"
SYMBOL = re.compile(r"^[A-Z]{1,5}(?:[.-][A-Z])?$")


def _value(v):
    if type(v) in (int, float) and math.isfinite(v):
        return v
    return None


def _bounded(value, limit=160):
    return value[:limit] if isinstance(value, str) else None


def _recent_article(raw, *, allowed, now):
    if not isinstance(raw, dict):
        return None
    tags = raw.get("symbols")
    if not isinstance(tags, list) or not any(s in allowed for s in tags):
        return None
    headline = _bounded(raw.get("headline"), 250)
    timestamp = raw.get("created_at")
    if not headline or not isinstance(timestamp, str):
        return None
    try:
        stamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        age = (now - stamp).total_seconds()
        if age < 0 or age > 72 * 3600:
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    link = raw.get("url")
    if not isinstance(link, str) or len(link) > 800:
        link = None
    if link:
        parsed = urlparse(link)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            link = None
    return {
        "headline": headline,
        "published_at": stamp.isoformat(),
        "source": _bounded(raw.get("source"), 80),
        "url": link,
        "symbols": [s for s in tags if s in allowed][:8],
        "verification": "PROVIDER_HEADLINE_ONLY_UNVERIFIED",
    }


async def fetch_recent_news(symbols, *, now=None, client_factory=httpx.AsyncClient):
    """Retrieve one bounded recent page; absent API entitlements => unavailable."""
    now = now or datetime.now(timezone.utc)
    symbols = [s for s in symbols[:5] if isinstance(s, str) and SYMBOL.fullmatch(s)]
    if not symbols:
        return {"status": "not_requested", "articles": [], "source": "Alpaca News"}
    try:
        headers = paper_credentials()
        async with client_factory(timeout=14.0, follow_redirects=False) as client:
            response = await client.get(
                NEWS_ENDPOINT, headers=headers,
                params={
                    "symbols": ",".join(symbols),
                    "start": (now - timedelta(hours=72)).isoformat(),
                    "sort": "desc",
                    "limit": 30,
                },
            )
            response.raise_for_status()
            data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("news"), list):
            raise ValueError("Malformed Alpaca news response")
        allowed = set(symbols)
        articles = []
        seen = set()
        for raw in data["news"]:
            item = _recent_article(raw, allowed=allowed, now=now)
            if item is None:
                continue
            key = (item["headline"], item["published_at"])
            if key in seen:
                continue
            seen.add(key)
            articles.append(item)
            if len(articles) >= 20:
                break
        return {"status": "retrieved" if articles else "no_recent_headlines",
                "articles": articles, "source": "Alpaca News",
                "queried_symbols": symbols, "retrieved_at": now.isoformat(),
                "coverage_note": "One newest page only; articles are publisher claims, not independently fact-checked."}
    except (RuntimeError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning("Stock news unavailable: %s", type(exc).__name__)
        return {"status": "unavailable", "articles": [], "source": "Alpaca News"}


async def enrich_stock_news(payload, *, fetcher=fetch_recent_news, max_candidates=5):
    candidates = payload.get("candidates", [])
    if not isinstance(candidates, list):
        return payload
    selected = [c for c in candidates[:max_candidates]
                if isinstance(c, dict) and isinstance(c.get("symbol"), str)
                and SYMBOL.fullmatch(c["symbol"])]
    if not selected:
        return payload
    try:
        result = await fetcher([c["symbol"] for c in selected])
    except Exception as exc:
        log.warning("Stock news provider failure: %s", type(exc).__name__)
        result = {"status": "unavailable", "articles": []}
    articles = result.get("articles", []) if isinstance(result, dict) else []
    status = result.get("status", "unavailable") if isinstance(result, dict) else "unavailable"
    if not isinstance(articles, list):
        articles, status = [], "unavailable"
    for candidate in selected:
        symbol = candidate["symbol"]
        subset = [dict(x) for x in articles if isinstance(x, dict) and symbol in x.get("symbols", [])][:8]
        candidate["news_evidence"] = {
            "status": "headlines_found" if subset else status if status != "retrieved" else "no_recent_headlines",
            "source": "Alpaca News", "headlines": subset,
            "interpretation": "News coverage and headlines only; no verified event or sentiment inference.",
        }
    return payload


def _financial_metric(periods, metric, kind):
    item = (periods.get(metric) or {}).get(kind)
    if not isinstance(item, dict):
        return None
    value = _value(item.get("value"))
    if value is None:
        return None
    return {"value": value,
            "period_end": _bounded(item.get("period_end"), 20),
            "filed": _bounded(item.get("filed"), 20),
            "unit": "USD"}


async def enrich_fundamentals(payload, *, lookup=fundamentals_analysis, max_candidates=2):
    """Limit expensive SEC XBRL lookups; failures remain explicit and nonfatal."""
    candidates = payload.get("candidates", [])
    if not isinstance(candidates, list):
        return payload
    for candidate in candidates[:max_candidates]:
        if not isinstance(candidate, dict) or not isinstance(candidate.get("symbol"), str):
            continue
        candidate["fundamental_evidence"] = {
            "status": "unavailable", "source": "SEC XBRL", "metrics": {},
            "verified_independently": False,
        }
        if not SYMBOL.fullmatch(candidate["symbol"]):
            continue
        try:
            d = await lookup(candidate["symbol"])
            if not isinstance(d, dict):
                continue
            periods = d.get("financial_periods")
            if not isinstance(periods, dict):
                continue
            analysis = d.get("fundamentals_analysis") or {}
            metrics = analysis.get("metrics") or {}
            quality = d.get("data_quality") or {}
            candidate["fundamental_evidence"] = {
                "status": "reported_with_warnings" if quality.get("warnings") else "reported",
                "source": "SEC XBRL",
                "retrieved_at": _bounded(d.get("retrieved_at_utc"), 45),
                "metrics": {
                    "quarterly_revenue": _financial_metric(periods, "revenue", "quarterly"),
                    "quarterly_net_income": _financial_metric(periods, "net_income", "quarterly"),
                    "total_assets": _financial_metric(periods, "total_assets", "instant"),
                    "total_liabilities": _financial_metric(periods, "total_liabilities", "instant"),
                    "quarterly_net_profit_margin": _value(metrics.get("quarterly_net_profit_margin")),
                    "liabilities_to_assets": _value(metrics.get("liabilities_to_assets")),
                },
                "warnings": [_bounded(x, 80) for x in (quality.get("warnings") or [])[:8] if isinstance(x, str)],
                "verified_independently": False,
            }
        except Exception as exc:
            log.warning("Fundamentals unavailable for %s: %s", candidate["symbol"], type(exc).__name__)
    return payload
