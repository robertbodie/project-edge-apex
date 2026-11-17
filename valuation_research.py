
"""EDGE Apex v0.9.10 — SEC + Alpaca valuation evidence.

Read-only. Does not execute orders or write to the database.
Valuation verification is deliberately withheld until source,
share-class, price, and accounting checks are completed.
"""
import datetime as dt
import math
import re

import httpx
from fastapi import APIRouter, HTTPException, Query

from company_research import (
    SEC, _get, _headers, company_research
)
from market_data import bars
from valuation_intelligence import analyze_valuation

router = APIRouter(
    prefix="/api/research",
    tags=["valuation-research"],
)

UTC = dt.timezone.utc


def _share_count(facts):
    """Find recent SEC DEI common shares outstanding observations."""
    dei = (facts.get("facts") or {}).get("dei") or {}
    concept = dei.get("EntityCommonStockSharesOutstanding") or {}
    rows = (concept.get("units") or {}).get("shares") or []
    today = dt.datetime.now(UTC).date()
    candidates = []

    for row in rows:
        if not isinstance(row, dict):
            continue

        if row.get("form") not in ("10-Q", "10-K"):
            continue

        if row.get("start"):
            continue

        try:
            end = dt.date.fromisoformat(row["end"])
            filed = dt.date.fromisoformat(row["filed"])
            value = float(row["val"])

            if not math.isfinite(value) or value <= 0:
                continue

            if end > filed or filed > today:
                continue

            candidates.append({
                "value": row["val"],
                "unit": "shares",
                "as_of": end.isoformat(),
                "filed": filed.isoformat(),
                "form": row["form"],
                "accession": row.get("accn"),
                "concept": "EntityCommonStockSharesOutstanding",
                "source": "SEC EDGAR",
            })

        except (KeyError, TypeError, ValueError, OverflowError):
            continue

    if not candidates:
        return None

    return max(
        candidates,
        key=lambda row: (row["as_of"], row["filed"]),
    )


def _annual_fact(research, name):
    return (
        (research.get("financial_periods") or {})
        .get(name, {})
        .get("annual")
    )


@router.get("/valuation")
async def valuation_research(
    symbol: str = Query(..., min_length=1, max_length=15),
):
    symbol = symbol.strip().upper()

    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")

    # Reuse the existing SEC research endpoint internally.
    # This performs SEC ticker, filing, and company-facts lookups.
    research = await company_research(symbol)

    # Reuse the existing authenticated Alpaca market-data code.
    # The last daily bar is a reference price, NOT a live quote.
    market = await bars(
        symbol=symbol,
        timeframe="1Day",
        limit=5,
        end=None,
    )

    candles = market.get("bars") or []
    latest = candles[-1] if candles else None

    price = latest["close"] if latest else None
    price_time = latest["timestamp"] if latest else None

    cik = research["cik"]
    headers = _headers()

    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=True,
    ) as client:
        facts = await _get(
            client,
            f"{SEC}/api/xbrl/companyfacts/CIK{cik}.json",
            headers,
        )

    if not isinstance(facts, dict):
        raise HTTPException(
            502,
            "SEC company facts response malformed",
        )

    shares = _share_count(facts)

    revenue = _annual_fact(research, "revenue")
    earnings = _annual_fact(research, "net_income")

    assets = (
        research.get("financial_periods", {})
        .get("total_assets", {})
        .get("instant")
    )

    cash = (
        research.get("financial_periods", {})
        .get("cash_and_equivalents", {})
        .get("instant")
    )

    warnings = []

    if latest is None:
        warnings.append("alpaca_reference_price_unavailable")

    if shares is None:
        warnings.append("sec_common_share_count_unavailable")
    else:
        age = (
            dt.datetime.now(UTC).date()
            - dt.date.fromisoformat(shares["as_of"])
        ).days

        if age < 0 or age > 180:
            warnings.append("sec_share_count_stale")

    if revenue is None or earnings is None:
        warnings.append("annual_financials_incomplete")
    elif (
        revenue["period_start"] != earnings["period_start"]
        or revenue["period_end"] != earnings["period_end"]
    ):
        warnings.append("annual_financial_period_mismatch")

    if assets and cash:
        if assets["period_end"] != cash["period_end"]:
            warnings.append("balance_sheet_period_mismatch")

    warnings.extend([
        "share_class_and_corporate_actions_unverified",
        "iex_daily_close_is_not_live_consolidated_price",
        "interest_bearing_debt_not_yet_extracted",
        "annual_free_cash_flow_not_yet_validated",
    ])

    # All verification flags remain False deliberately.
    # SEC retrieval alone does not prove share-class coverage,
    # accounting comparability or corporate-action adjustments.
    valuation = analyze_valuation(
        symbol=symbol,
        share_price=price,
        price_timestamp=price_time,
        price_source="alpaca_iex_raw_daily_close" if latest else None,
        shares_outstanding=shares["value"] if shares else None,
        shares_as_of=shares["as_of"] if shares else None,
        annual_revenue=revenue["value"] if revenue else None,
        annual_net_income=earnings["value"] if earnings else None,
        financial_period_end=(
            revenue["period_end"] if revenue else None
        ),
        annual_free_cash_flow=None,
        total_debt=None,
        cash_and_equivalents=cash["value"] if cash else None,
        balance_sheet_as_of=(
            cash["period_end"] if cash else None
        ),
        share_count_verified=False,
        financials_verified=False,
        cash_flow_verified=False,
        debt_verified=False,
    )

    return {
        "version": "0.9.10",
        "symbol": symbol,
        "company": research["company"],
        "cik": cik,
        "retrieved_at_utc": dt.datetime.now(
            UTC
        ).isoformat(),
        "market_evidence": {
            "reference_price_usd": price,
            "timestamp": price_time,
            "provider": "alpaca",
            "feed": market.get("feed"),
            "timeframe": "1Day",
            "adjustment": market.get("adjustment"),
            "is_live_quote": False,
        },
        "share_count_evidence": shares,
        "annual_financial_evidence": {
            "revenue": revenue,
            "net_income": earnings,
        },
        "balance_sheet_evidence": {
            "total_assets": assets,
            "cash_and_equivalents": cash,
            "interest_bearing_debt": None,
        },
        "valuation_analysis": valuation,
        "integration_warnings": warnings,
        "valuation_verified": False,
        "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "note": (
            "Source evidence only. SEC shares may not represent "
            "all economic share classes or current diluted shares. "
            "Daily IEX closes are not live consolidated quotes. "
            "No investment recommendation."
        ),
    }
