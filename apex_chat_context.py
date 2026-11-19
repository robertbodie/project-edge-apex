"""Bounded, source-labeled evidence assembly for open-ended Apex chat.

Background jobs own scheduled scans. Chat uses saved research for broad market
questions and optionally obtains a specific stock's completed IEX daily bars.
This module cannot place orders, change broker state, or fabricate live news.
"""
import asyncio
import logging
import math
import re
from datetime import datetime, timezone

from apex_intelligence_brief import get_persisted_brief
from market_data import bars as stock_bars
from technical_analysis import analyze_bars
from sentinel_evidence_enrichment import fetch_recent_news

log = logging.getLogger("edge-apex.chat-evidence")

MARKET_INTENT = re.compile(
    r"\b(trades?|trading|stocks?|shares?|equities|markets?|tickers?|"
    r"opportunit(?:y|ies)|signals?|breakouts?|setups?|watchlist|portfolio|"
    r"momentum|price|prices|technical|charts?|rsi|macd|crypto|bitcoin|"
    r"ethereum|solana|doge|xrp|altcoins?|bullish|bearish|selloff|"
    r"earnings|insiders?|filings|rall(?:y|ies)|developing)\b", re.I
)
# The status of saved scans is helpful for follow-up questions as well.
FOLLOWUP = re.compile(
    r"\b(what about|and what|why|how about|how does|which one|"
    r"any update|what next|what changed|is it|should i|continue|explain)\b", re.I
)
NAMED_STOCKS = {
    "AAPL": ("apple", "aapl"),
    "MSFT": ("microsoft", "msft"),
    "NVDA": ("nvidia", "nvda"),
    "TSLA": ("tesla", "tsla"),
    "AMZN": ("amazon", "amzn"),
    "META": ("meta",),
    "GOOGL": ("alphabet", "google", "googl"),
    "SPY": ("spy",),
    "QQQ": ("qqq",),
    "IWM": ("iwm",),
}
SYMBOL_PATTERN = re.compile(r"^[A-Z]{1,5}(?:[.-][A-Z])?$")


def is_market_question(message, history=()):
    if MARKET_INTENT.search(message) or requested_stock(message):
        return True
    if FOLLOWUP.search(message):
        for turn in list(history)[-6:]:
            if getattr(turn, "role", None) == "user" and MARKET_INTENT.search(
                getattr(turn, "content", "")
            ):
                return True
    return False


def requested_stock(message):
    """A single explicit symbol/known issuer, not guessed from ordinary words."""
    for match in re.finditer(r"(?<!\w)\$([A-Z]{1,5}(?:[.-][A-Z])?)\b", message):
        return match.group(1)
    for match in re.finditer(
        r"\b(?:ticker|symbol)\s*[:=]?\s*([A-Z]{1,5}(?:[.-][A-Z])?)\b",
        message, flags=re.I
    ):
        ticker = match.group(1).upper()
        if ticker not in ("FOR", "IS", "THE", "AND", "ON"):
            return ticker
    # Known company/symbol aliases; avoid accidental fragments like I/AI/US.
    for ticker, aliases in NAMED_STOCKS.items():
        if any(re.search(r"\b" + re.escape(alias) + r"\b", message, re.I)
               for alias in aliases):
            return ticker
    return None


def _safe_string(value, limit=120):
    if not isinstance(value, str):
        return None
    # Strip controls from external headlines to avoid prompt/control injection.
    return re.sub(r"[\x00-\x1f\x7f]", " ", value)[:limit]


def _clean_int(value):
    return value if type(value) is int and 0 <= value <= 1000000 else None


def _safe_candidate(item):
    if not isinstance(item, dict):
        return None
    symbol = item.get("symbol")
    if not isinstance(symbol, str) or not SYMBOL_PATTERN.fullmatch(symbol):
        return None
    output = {
        "symbol": symbol,
        "stage": _safe_string(item.get("stage"), 45),
        "as_of": _safe_string(item.get("as_of"), 50),
        "conditions_met": _clean_int(item.get("conditions_met")),
        "conditions_total": _clean_int(item.get("conditions_total")),
        "fundamentals_coverage": _safe_string(item.get("fundamentals_status"), 40),
        "news_coverage": _safe_string(item.get("news_status"), 40),
        "insider_filing_coverage": _safe_string(item.get("public_insider_status"), 40),
        "headline_count": _clean_int(item.get("news_headline_count")),
        "snapshot_priority_points": (
            item.get("prefilter_priority_points")
            if type(item.get("prefilter_priority_points")) in (int,float)
            and math.isfinite(item["prefilter_priority_points"])
            and 0 <= item["prefilter_priority_points"] <= 150 else None
        ),
    }
    headlines = item.get("recent_headlines")
    if isinstance(headlines, list):
        output["headlines_unverified"] = [
            {
                "title": _safe_string(a.get("headline"), 180),
                "published_at": _safe_string(a.get("published_at"), 50),
                "publisher": _safe_string(a.get("publisher"), 60),
            }
            for a in headlines[:2] if isinstance(a, dict)
        ]
    return output


def compact_saved_brief(data):
    """Strictly bound the DB snapshot before sending it to Groq."""
    if not isinstance(data, dict):
        raise ValueError("Invalid persisted market brief")
    stocks = data.get("stock") or {}
    crypto = data.get("crypto") or {}
    if not isinstance(stocks, dict) or not isinstance(crypto, dict):
        raise ValueError("Invalid saved scan shapes")
    candidates = [
        result for row in (stocks.get("candidates") or [])[:8]
        if (result := _safe_candidate(row)) is not None
    ]
    assets = []
    for row in (crypto.get("assets") or [])[:10]:
        if not isinstance(row, dict):
            continue
        pair = row.get("pair")
        if not isinstance(pair, str) or not re.fullmatch(r"[A-Z0-9]{2,12}-USD", pair):
            continue
        assets.append({
            "pair": pair,
            "classification": _safe_string(row.get("classification"), 40),
            "status": _safe_string(row.get("status"), 30),
            "conditions_met": _clean_int(row.get("conditions_met")),
            "conditions_total": _clean_int(row.get("conditions_total")),
        })
    coverage = stocks.get("rolling_coverage_24h")
    if not isinstance(coverage, dict):
        coverage = {}
    safe_coverage = {
        "status": _safe_string(coverage.get("status"), 30),
        "scans_recorded_24h": _clean_int(coverage.get("scans_recorded_24h")),
        "last_scan_age_minutes": _clean_int(coverage.get("last_scan_age_minutes")),
        "directory_pages_touched_24h": _clean_int(coverage.get("directory_pages_touched_24h")),
        "directory_pages_total": _clean_int(coverage.get("directory_pages_total")),
        "unique_history_symbols_24h": _clean_int(coverage.get("unique_history_symbols_24h")),
        "history_analyses_24h": _clean_int(coverage.get("history_analyses_24h")),
        "snapshot_symbols_requested_24h": _clean_int(coverage.get("snapshot_symbols_requested_24h")),
        "unique_snapshots_received_24h": _clean_int(coverage.get("unique_snapshots_received_24h")),
        "broad_universe_count": _clean_int(coverage.get("broad_universe_count")),
        "prefilter_passes_24h": _clean_int(coverage.get("prefilter_passes_24h")),
        "last_scan_snapshot_requested": _clean_int(coverage.get("last_scan_snapshot_requested")),
        "last_scan_snapshot_received": _clean_int(coverage.get("last_scan_snapshot_received")),
        "last_scan_prefilter_valid": _clean_int(coverage.get("last_scan_prefilter_valid")),
        "scope": "directory_pages_are_samples_not_full_market_analysis",
    }
    stored_decisions = stocks.get("decision_engine") or {}
    if not isinstance(stored_decisions,dict):
        stored_decisions = {}
    compact_decisions = []
    for decision in (stored_decisions.get("decisions") or [])[:6]:
        if not isinstance(decision,dict):
            continue
        name = decision.get("symbol")
        label = decision.get("label")
        if not isinstance(name,str) or not SYMBOL_PATTERN.fullmatch(name):
            continue
        if label not in ("WATCH","REJECT","PAPER_TEST_CANDIDATE"):
            continue
        compact_decisions.append({
            "symbol":name,"label":label,
            "priority_points":_clean_int(decision.get("priority_points")),
            "reasons":[_safe_string(s,70) for s in
                       (decision.get("reasons") or [])[:4] if isinstance(s,str)],
            "contradictions":[_safe_string(s,70) for s in
                              (decision.get("contradictions") or [])[:4] if isinstance(s,str)],
            "data_gaps":[_safe_string(s,70) for s in
                         (decision.get("data_gaps") or [])[:4] if isinstance(s,str)],
        })
    return {
        "source": "Stored Sentinel scans (not a live quote)",
        "generated_at": _safe_string(data.get("generated_at"), 50),
        "scope": "rolling broad stock screening (up to 400/request window) plus ten public hourly-crypto pairs; not the entire market in a single scan",
        "stock": {
            "status": _safe_string(stocks.get("status"), 30),
            "last_scan_at": _safe_string(stocks.get("recorded_at"), 50),
            "age_seconds": _clean_int(stocks.get("age_seconds")),
            "symbols_analyzed": _clean_int(stocks.get("analyzed_count")),
            "candidate_count": _clean_int(stocks.get("candidate_count")),
            "rolling_coverage_24h": safe_coverage,
            "apex_research_decisions": {
                "status":_safe_string(stored_decisions.get("status"),40),
                "evaluated_at":_safe_string(stored_decisions.get("evaluated_at"),50),
                "decisions":compact_decisions,
                "paper_test_candidate_does_not_authorize_order":True,
            },
            "latest_analysis_funnel": {
                "snapshot_requested": _clean_int((stocks.get("funnel") or {}).get("snapshots_requested")),
                "snapshot_received": _clean_int((stocks.get("funnel") or {}).get("snapshots_received")),
                "snapshot_prefilter_passed": _clean_int((stocks.get("funnel") or {}).get("snapshots_eligible")),
                "history_attempted": _clean_int((stocks.get("funnel") or {}).get("history_requests")),
                "historical_analyses": _clean_int((stocks.get("funnel") or {}).get("historical_analyses")),
            },
            "candidates": candidates,
        },
        "crypto": {
            "status": _safe_string(crypto.get("status"), 30),
            "last_scan_at": _safe_string(crypto.get("retrieved_at"), 50),
            "age_seconds": _clean_int(crypto.get("age_seconds")),
            "pairs_analyzed": _clean_int(crypto.get("analyzed_count")),
            "assets": assets,
        },
    }


async def saved_market_evidence(question, history=(), *, reader=None):
    if not is_market_question(question, history):
        return None, "not_requested"
    try:
        # Existing FastAPI route is synchronous and uses psycopg.
        raw = await asyncio.wait_for(
            asyncio.to_thread(reader or get_persisted_brief), timeout=12
        )
        clean = compact_saved_brief(raw)
        has_scans = bool(clean["stock"]["last_scan_at"]
                         or clean["crypto"]["last_scan_at"])
        return clean, "server_saved" if has_scans else "no_scans"
    except Exception:
        log.warning("Apex saved market snapshot unavailable")
        return None, "unavailable"


def _finite(value):
    return (type(value) in (int, float) and math.isfinite(value))


async def stock_evidence(question, *, bars_reader=None, news_reader=None):
    ticker = requested_stock(question)
    if ticker is None:
        return None, "not_requested"
    bars_ok = False
    out = {"symbol": ticker, "daily_candles": "unavailable"}
    try:
        data = await (bars_reader or stock_bars)(
            symbol=ticker, timeframe="1Day", limit=120, end=None
        )
        candle_rows = data.get("bars")
        if not isinstance(candle_rows, list):
            raise ValueError("Missing stock bars")
        values = analyze_bars(candle_rows)
        bars_ok = True
        out = {
            "symbol": ticker,
            "provider": "Alpaca IEX historical daily bars",
            "timeframe": "1Day",
            "as_of_completed_bar": values["latest_timestamp"],
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "scope": "historical daily candles; not a live tradeable quote",
            "indicators": {
                key: v for key in (
                    "latest_close", "sma20", "sma50", "rsi14",
                    "atr14", "momentum_20_percent", "relative_volume",
                    "breakout_20", "breakdown_20", "trend_bullish",
                ) if _finite(v := values.get(key)) or type(v) is bool
            },
        }
    except Exception:
        log.warning("Verified stock candle evidence unavailable for %s", ticker)
    # News can still be useful when daily IEX candles are unavailable.
    try:
        news = await (news_reader or fetch_recent_news)([ticker])
        out["news"] = {
            "status": _safe_string(news.get("status"), 40),
            "source": "Alpaca News headlines (not independent verification)",
            "retrieved_at": _safe_string(news.get("retrieved_at"), 50),
            "articles": [
                {
                    "headline_unverified": _safe_string(a.get("headline"), 190),
                    "published_at": _safe_string(a.get("published_at"), 50),
                    "publisher": _safe_string(a.get("source"), 70),
                }
                for a in (news.get("articles") or [])[:3] if isinstance(a, dict)
            ],
        }
    except Exception:
        out["news"] = {"status": "unavailable"}
    news_ok = out.get("news", {}).get("status") in (
        "retrieved", "no_recent_headlines", "headlines_found"
    )
    return out, ("server_verified" if bars_ok else
                 "server_partial" if news_ok else "unavailable")
