"""Apex deterministic evidence-fusion research decisions (version 2.0).

Uses evidence already saved in scheduled Sentinel snapshots. This module
cannot read broker credentials, submit orders, or enable trading. Scores are
transparent PRIORITY POINTS, never win probabilities or validated forecasts.
Each stock scan persists its first evaluation alongside the original evidence.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

VERSION = "APEX_EVIDENCE_V2_0"
SYMBOL = re.compile(r"^[A-Z]{1,5}(?:[.-][A-Z])?$")
IMPORTANT_NEWS = re.compile(
    r"\b(bankruptcy|chapter\s*11|delist(?:ed|ing)?|going\s+concern|"
    r"accounting\s+fraud|sec\s+investigation|trading\s+halt)\b", re.I
)
CONFIRMED = "confirmed_breakout"
WATCH_STAGES = {"developing", "unconfirmed_breakout", "retest_candidate"}
KNOWN_NEWS = {"headlines_found", "no_recent_headlines"}
KNOWN_FUNDAMENTALS = {"reported", "reported_with_warnings"}
ETFS = {"SPY", "QQQ", "IWM"}
MAX_DECISIONS = 12


def _utc(value):
    if not isinstance(value, str) or len(value) > 48:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _finite(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _status(evidence):
    if not isinstance(evidence, dict):
        return "not_checked"
    value = evidence.get("status")
    return value if isinstance(value, str) and len(value) <= 55 else "unavailable"


def _price(value):
    x = _finite(value)
    return round(x, 4) if x is not None and x > 0 else None


def _recent_major_headline(news, now):
    if not isinstance(news, dict):
        return False
    for a in (news.get("headlines") or [])[:8]:
        if not isinstance(a, dict):
            continue
        stamp = _utc(a.get("published_at"))
        title = a.get("headline")
        if stamp is not None and isinstance(title, str):
            age = now - stamp
            if timedelta(0) <= age <= timedelta(hours=24) and IMPORTANT_NEWS.search(title):
                # Headline is a publisher claim, NOT a verified adverse event.
                return True
    return False


def _recent_purchase(insider, now):
    if not isinstance(insider, dict):
        return False
    for t in (insider.get("verified_transactions") or [])[:30]:
        if not isinstance(t, dict) or t.get("direction") != "open_market_purchase":
            continue
        when = _utc(t.get("transaction_date"))
        if when is None and isinstance(t.get("transaction_date"), str):
            try:
                when = datetime.fromisoformat(t["transaction_date"]).replace(
                    tzinfo=timezone.utc)
            except (ValueError, TypeError):
                pass
        if when is not None and timedelta(0) <= now-when <= timedelta(days=90):
            return True
    return False


def assess_stock(candidate, *, now):
    """Classify a single fully-formed candidate from bounded public evidence.

    REJECT is a screen rejection, not advice to short/sell.
    WATCH reflects a technical candidate needing confirmation or review.
    PAPER_TEST_CANDIDATE means research eligible for *separate* paper gates,
    not an order approval. Failing data is never filled in by an LLM.
    """
    if not isinstance(candidate, dict) or not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("Invalid decision context")
    symbol = candidate.get("symbol")
    if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol):
        raise ValueError("Invalid stock symbol")
    technical = candidate.get("indicators") or {}
    if not isinstance(technical, dict):
        technical = {}
    news = candidate.get("news_evidence") or {}
    fund = candidate.get("fundamental_evidence") or {}
    insider = candidate.get("insider_intelligence") or {}
    news = news if isinstance(news, dict) else {}
    fund = fund if isinstance(fund, dict) else {}
    insider = insider if isinstance(insider, dict) else {}
    stage = candidate.get("stage") if isinstance(candidate.get("stage"), str) else "unknown"
    bar_at = _utc(candidate.get("as_of"))
    stale_bar = bar_at is None or (now-bar_at > timedelta(days=6)
               or now-bar_at < timedelta(minutes=-5))
    reasons, risks, next_checks = [], [], []
    contradictions = []
    gaps = []
    priority = 0
    source_status = {
        "technical": "stale_or_missing" if stale_bar else "completed_daily_bar",
        "news": _status(news),
        "fundamentals": "not_applicable_etf" if symbol in ETFS else _status(fund),
        "public_insider_filings": "not_applicable_etf" if symbol in ETFS else _status(insider),
    }
    evidence_count = 0
    conditions = candidate.get("conditions_met")
    total = candidate.get("conditions_total")
    if type(conditions) is int and type(total) is int and 0 <= conditions <= total <= 12:
        evidence_count = conditions
        priority += min(2, conditions // 3)
    else:
        gaps.append("technical_conditions_unknown")
    if stage == CONFIRMED:
        priority += 4
        reasons.append("daily_close_breakout_classified")
        next_checks.append("Verify a fresh bid/ask and independent entry conditions")
    elif stage in WATCH_STAGES:
        priority += 2
        reasons.append("unconfirmed_technical_setup")
        next_checks.append("Wait for confirmed completed-bar price and volume evidence")
    else:
        reasons.append("no_qualifying_breakout_pattern")
    rv = _finite(technical.get("relative_volume"))
    momentum = _finite(technical.get("momentum_20_percent"))
    if rv is not None and rv >= 1.5:
        priority += 1
        reasons.append("daily_relative_volume_confirmed")
    else:
        next_checks.append("Confirm sustained relative volume above 1.5x")
    if momentum is not None and momentum > 0:
        priority += 1
        reasons.append("positive_20_day_momentum")
    elif momentum is not None and momentum < 0:
        contradictions.append("bearish_20_day_momentum_vs_long_setup")
    else:
        gaps.append("momentum_unavailable")
    if _status(news) in KNOWN_NEWS:
        if _status(news) == "headlines_found":
            reasons.append("recent_publisher_headlines_available_not_verified")
        else:
            reasons.append("no_recent_headlines_found_in_bounded_provider_page")
    else:
        gaps.append("news_coverage_unavailable")
    if _recent_major_headline(news, now):
        contradictions.append("unverified_major_headline_requires_human_review")
        risks.append("A potentially material headline must be checked against original disclosures")
    if symbol not in ETFS:
        if _status(fund) not in KNOWN_FUNDAMENTALS:
            gaps.append("fundamentals_coverage_unavailable")
        else:
            metrics = fund.get("metrics") if isinstance(fund.get("metrics"), dict) else {}
            margin = _finite(metrics.get("quarterly_net_profit_margin"))
            if margin is not None and margin < -0.20:
                contradictions.append("severely_negative_reported_quarterly_margin")
            elif margin is not None and margin < 0:
                risks.append("Reported quarterly profitability is negative")
            elif margin is not None and margin > 0:
                priority += 1
                reasons.append("positive_reported_quarterly_margin")
            leverage = _finite(metrics.get("liabilities_to_assets"))
            if leverage is not None and leverage > 1:
                risks.append("Reported liabilities exceed assets")
            if _status(fund) == "reported_with_warnings":
                risks.append("Issuer financial data has quality warnings")
        # Public insider activity is contextual; lack of a filing/purchase is
        # never classified as a bearish prediction.
        if _status(insider) in {"not_checked", "unavailable", "filing_metadata_only"}:
            gaps.append("insider_transactions_not_fully_verified")
        if _recent_purchase(insider, now):
            priority += 1
            reasons.append("reported_recent_open_market_insider_purchase")
    else:
        reasons.append("etf_company_fundamentals_and_insider_exempt")
    if type(conditions) is int and type(total) is int and conditions < 4:
        next_checks.append("Wait until at least 4 of the 6 technical conditions are met")
    if stale_bar:
        gaps.append("daily_price_bar_missing_or_stale")
    if stage not in {CONFIRMED, *WATCH_STAGES} or stale_bar:
        label = "REJECT"
    elif (stage == CONFIRMED and rv is not None and rv >= 1.5
          and momentum is not None and momentum > 0
          and evidence_count >= 4
          and _status(news) in KNOWN_NEWS
          and (symbol in ETFS or _status(fund) in KNOWN_FUNDAMENTALS)
          and not contradictions):
        label = "PAPER_TEST_CANDIDATE"
    else:
        label = "WATCH"
    if label == "PAPER_TEST_CANDIDATE":
        next_checks.extend([
            "Run a fresh execution-price and spread check",
            "Apply separate broker equity, sizing, risk and order-claim gates",
            "Keep all real-money execution disabled",
        ])
    elif label == "REJECT":
        next_checks.append("Wait for a new valid completed-bar setup before reconsidering")
    if not next_checks:
        next_checks.append("Collect missing or conflicting evidence before reconsidering")
    # These may be historical *levels*, not executable entries or stop orders.
    resistance = _price(candidate.get("resistance_20"))
    support = _price(candidate.get("support_20"))
    if resistance is not None:
        next_checks.append(f"Compare next completed close against resistance {resistance:.4f}")
    if support is not None:
        risks.append(f"Historical support reference {support:.4f} is not a stop order")
    return {
        "version": VERSION, "symbol":symbol,
        "label":label, "priority_points": min(priority, 10),
        "score_meaning":"descriptive research ranking_only_not_win_probability",
        "stage":stage, "signal_as_of":bar_at.isoformat() if bar_at else None,
        "reasons":list(dict.fromkeys(reasons))[:8],
        "contradictions":list(dict.fromkeys(contradictions))[:6],
        "data_gaps":list(dict.fromkeys(gaps))[:7],
        "risks":list(dict.fromkeys(risks))[:5],
        "watch_next":list(dict.fromkeys(next_checks))[:6],
        "source_status":source_status,
        "historical_resistance":resistance,
        "historical_support":support,
        "execution_authorized":False,
        "trading_enabled":False,
        "note":"Research verdict only. A paper-test candidate is NOT an order or validation of profitability.",
    }


def evaluate_stock_scan(payload, *, now=None):
    """Add immutable-at-write decision data to the saved Sentinel stock scan."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or not isinstance(payload, dict):
        raise ValueError("Invalid stored scan")
    candidates = payload.get("candidates")
    if not isinstance(candidates, list):
        raise ValueError("Missing saved candidates")
    decisions = []
    for item in candidates[:MAX_DECISIONS]:
        if not isinstance(item, dict):
            continue
        try:
            decisions.append(assess_stock(item, now=now))
        except (ValueError, TypeError):
            continue
    decisions.sort(key=lambda x: (
        {"PAPER_TEST_CANDIDATE":0, "WATCH":1, "REJECT":2}[x["label"]],
        -x["priority_points"], x["symbol"]
    ))
    counts = {k:sum(d["label"]==k for d in decisions) for k in (
        "PAPER_TEST_CANDIDATE","WATCH","REJECT")}
    payload["apex_decision_engine"] = {
        "version": VERSION, "evaluated_at":now.isoformat(),
        "recorded_from":"persisted_sentinel_public_research",
        "source_window":"one_rotating_stock_scan_not_entire_market",
        "counts":counts, "evaluated_count":len(decisions),
        "decisions":decisions,
        "execution_authorized":False,"trading_enabled":False,
        "not_paper_broker_order":True,
    }
    return payload


def crypto_research_decisions(assets, *, scan_at, now):
    """Conservative crypto WATCH/REJECT summaries; no crypto paper approval."""
    if not isinstance(assets,list) or not isinstance(now,datetime) or now.tzinfo is None:
        return []
    scanned_at = _utc(scan_at)
    stale = (scanned_at is None or now-scanned_at > timedelta(hours=3)
             or now-scanned_at < timedelta(minutes=-5))
    results = []
    for row in assets[:10]:
        if not isinstance(row,dict):
            continue
        pair = row.get("pair")
        if not isinstance(pair,str) or not re.fullmatch(r"[A-Z0-9]{2,12}-USD",pair):
            continue
        valid = row.get("status") == "analyzed" and not stale
        promising = row.get("classification") not in ("no_setup",None)
        label = "WATCH" if valid and promising else "REJECT"
        results.append({
            "symbol":pair,"label":label,"priority_points":None,
            "source_status":{"technical":"saved_coinbase_hourly_research" if valid else "stale_or_missing"},
            "reasons":(["crypto_hourly_pattern_needs_independent_validation"]
                       if label=="WATCH" else ["no_fresh_qualifying_hourly_pattern"]),
            "contradictions":[],"data_gaps":["no_crypto_fundamental_or_news_fusion"],
            "watch_next":["Require a fresh market-price and independent paper strategy gate"],
            "execution_authorized":False,"trading_enabled":False,
            "score_meaning":"no_profit_forecast",
        })
    return results
