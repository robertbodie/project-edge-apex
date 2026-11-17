"""EDGE Apex v0.9.11 — integrated, read-only indicative valuation.

Replace valuation_research.py with this file. Existing app.py router registration
remains unchanged. No orders, database writes, scheduling or investment advice.
"""
import datetime as dt
import math
import re

import httpx
from fastapi import APIRouter, HTTPException, Query

from company_research import SEC, _get, _headers, company_research
from market_data import bars

router = APIRouter(prefix="/api/research", tags=["valuation-research"])
UTC = dt.timezone.utc

# Ordered by preference. Never add alternative capex concepts together.
CAPEX = ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets")
OCF = ("NetCashProvidedByUsedInOperatingActivities",)
# A total-debt concept is preferable to assembling potentially overlapping pieces.
TOTAL_DEBT = ("LongTermDebtAndFinanceLeaseObligationsIncludingCurrentMaturities",
              "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
              "LongTermDebt", "LongTermDebtAndFinanceLeaseObligations")
CURRENT_DEBT = ("LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent")
NONCURRENT_DEBT = ("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligationsNoncurrent")
SHORT_BORROWINGS = ("ShortTermBorrowings", "ShortTermDebtCurrent")


def _date(value):
    try:
        return dt.date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def _number(value, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    n = float(value)
    if not math.isfinite(n) or (n <= 0 if positive else n < 0):
        return None
    return n


def _facts(facts, namespace, concept, unit, duration):
    rows = (((facts.get("facts") or {}).get(namespace) or {}).get(concept) or {}).get("units", {}).get(unit, [])
    today = dt.datetime.now(UTC).date()
    out = []
    for r in rows:
        if not isinstance(r, dict) or r.get("form") not in ("10-Q", "10-K"):
            continue
        end, filed, start = _date(r.get("end")), _date(r.get("filed")), _date(r.get("start"))
        val = _number(r.get("val"), positive=(unit == "shares"))
        if end is None or filed is None or val is None or end > filed or filed > today:
            continue
        if duration and (start is None or not 330 <= (end - start).days <= 380):
            continue
        if not duration and start is not None:
            continue
        out.append({"value": val, "unit": unit, "concept": concept,
                    "period_start": start.isoformat() if start else None,
                    "period_end": end.isoformat(), "filed": filed.isoformat(),
                    "form": r["form"], "accession": r.get("accn")})
    return out


def _latest(facts, namespace, concepts, unit="USD", duration=False, period=None):
    candidates = []
    sequence = 0
    for rank, concept in enumerate(concepts):
        for row in _facts(facts, namespace, concept, unit, duration):
            if period and (row["period_start"], row["period_end"]) != period:
                continue
            sequence += 1
            candidates.append((row["period_end"], row["filed"], -rank, sequence, row))
    return max(candidates, default=(None, None, None, None, None))[-1]


def _annual_cash_flow(facts):
    ocf = _latest(facts, "us-gaap", OCF, duration=True)
    if not ocf:
        return {"operating_cash_flow": None, "capital_expenditures": None,
                "free_cash_flow_usd": None, "warning": "annual_ocf_unavailable"}
    period = (ocf["period_start"], ocf["period_end"])
    capex = _latest(facts, "us-gaap", CAPEX, duration=True, period=period)
    if not capex:
        return {"operating_cash_flow": ocf, "capital_expenditures": None,
                "free_cash_flow_usd": None, "warning": "matching_annual_capex_unavailable"}
    return {"operating_cash_flow": ocf, "capital_expenditures": capex,
            "free_cash_flow_usd": round(ocf["value"] - capex["value"], 2),
            "warning": ("productive_assets_scope_broader_than_ppe"
                        if capex["concept"] == "PaymentsToAcquireProductiveAssets" else None)}


def _debt(facts, balance_date):
    if not balance_date:
        return {"value": None, "method": "unavailable", "components": [],
                "warning": "balance_sheet_date_unavailable"}
    period = (None, balance_date)
    total = _latest(facts, "us-gaap", TOTAL_DEBT, duration=False, period=period)
    short = _latest(facts, "us-gaap", SHORT_BORROWINGS, duration=False, period=period)
    if total:
        # Some total-debt concepts exclude short-term borrowing. Do not add
        # it without verifying scope, to avoid a false enterprise value.
        return {"value": total["value"] if not short else None,
                "method": "reported_long_term_total",
                "components": [x for x in (total, short) if x],
                "warning": ("short_term_borrowing_scope_unverified" if short
                            else "other_debt_classes_may_be_missing")}
    current = _latest(facts, "us-gaap", CURRENT_DEBT, duration=False, period=period)
    noncurrent = _latest(facts, "us-gaap", NONCURRENT_DEBT, duration=False, period=period)
    if current and noncurrent and not short:
        return {"value": current["value"] + noncurrent["value"],
                "method": "current_plus_noncurrent", "components": [current, noncurrent],
                "warning": "other_debt_classes_may_be_missing"}
    return {"value": None, "method": "incomplete", "components": [x for x in (current, noncurrent, short) if x],
            "warning": "debt_components_incomplete_or_overlapping"}


def _safe_ratio(n, d):
    return round(n / d, 4) if n is not None and d is not None and d > 0 else None


@router.get("/valuation")
async def valuation_research(symbol: str = Query(..., min_length=1, max_length=15)):
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")

    research = await company_research(symbol)
    market = await bars(symbol=symbol, timeframe="1Day", limit=5, end=None)
    latest = (market.get("bars") or [None])[-1]
    price = _number(latest.get("close"), positive=True) if latest else None
    stamp = latest.get("timestamp") if latest else None
    now = dt.datetime.now(UTC)
    try:
        timestamp = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None
        if timestamp and timestamp.tzinfo:
            timestamp = timestamp.astimezone(UTC)
        else:
            timestamp = None
    except (ValueError, TypeError, AttributeError):
        timestamp = None
    price_age_hours = round((now - timestamp).total_seconds() / 3600, 2) if timestamp else None
    price_usable = bool(price and price_age_hours is not None and 0 <= price_age_hours <= 96)

    cik = str(research["cik"])
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        facts = await _get(client, f"{SEC}/api/xbrl/companyfacts/CIK{cik}.json", _headers())
    if not isinstance(facts, dict):
        raise HTTPException(502, "SEC company facts response malformed")

    shares = _latest(facts, "dei", ("EntityCommonStockSharesOutstanding",), unit="shares")
    today = now.date()
    share_age = (today - _date(shares["period_end"])).days if shares else None
    shares_usable = bool(shares and share_age is not None and 0 <= share_age <= 180)
    # SEC DEI share counts may omit other classes or be dated differently
    # from the market quote. We therefore call the result indicative.

    annual = research.get("financial_periods") or {}
    revenue = (annual.get("revenue") or {}).get("annual")
    income = (annual.get("net_income") or {}).get("annual")
    annual_match = bool(revenue and income and
                        revenue.get("period_start") == income.get("period_start") and
                        revenue.get("period_end") == income.get("period_end"))
    annual_age = (today - _date(revenue["period_end"])).days if revenue and _date(revenue.get("period_end")) else None
    annual_usable = bool(annual_match and annual_age is not None and 0 <= annual_age <= 500)

    cash = (annual.get("cash_and_equivalents") or {}).get("instant")
    cash_value = _number(cash.get("value")) if cash else None
    balance_date = cash.get("period_end") if cash else None
    balance_age = (today - _date(balance_date)).days if _date(balance_date) else None
    balance_usable = balance_age is not None and 0 <= balance_age <= 180
    debt = _debt(facts, balance_date)
    flow = _annual_cash_flow(facts)
    flow_end = _date(flow["operating_cash_flow"]["period_end"]) if flow["operating_cash_flow"] else None
    flow_age = (today - flow_end).days if flow_end else None
    flow_usable = bool(flow["free_cash_flow_usd"] is not None and flow_age is not None
                       and 0 <= flow_age <= 500)

    market_cap = price * shares["value"] if price_usable and shares_usable else None
    earnings = _number(income.get("value"), positive=True) if income else None
    sales = _number(revenue.get("value"), positive=True) if revenue else None
    enterprise_value = (market_cap + debt["value"] - cash_value
                        if market_cap is not None and debt["value"] is not None
                        and cash_value is not None and balance_usable else None)
    fcf = flow["free_cash_flow_usd"] if flow_usable else None
    warnings = ["iex_daily_close_not_live_or_consolidated",
                "sec_share_classes_and_corporate_actions_not_independently_verified",
                "debt_scope_not_independently_verified",
                "annual_fcf_is_fiscal_year_not_ttm"]
    if not price_usable: warnings.append("price_missing_or_older_than_96_hours")
    if not shares_usable: warnings.append("shares_missing_or_older_than_180_days")
    if not annual_usable: warnings.append("annual_financials_missing_mismatched_or_stale")
    if not balance_usable: warnings.append("balance_sheet_missing_or_stale")
    if not flow_usable: warnings.append("matching_annual_cash_flow_missing_or_stale")
    if debt["warning"]: warnings.append(debt["warning"])
    if flow["warning"]: warnings.append(flow["warning"])
    if flow["operating_cash_flow"] and revenue and flow["operating_cash_flow"]["period_end"] != revenue.get("period_end"):
        warnings.append("fcf_and_revenue_different_fiscal_years")

    return {
        "version": "0.9.11", "symbol": symbol, "company": research.get("company"),
        "cik": cik, "retrieved_at_utc": now.isoformat(),
        "market_evidence": {"reference_price_usd": price, "timestamp": stamp,
                            "price_age_hours": price_age_hours, "provider": "alpaca",
                            "feed": market.get("feed"), "timeframe": "1Day",
                            "adjustment": market.get("adjustment"), "is_live_quote": False},
        "share_count_evidence": shares,
        "annual_financial_evidence": {"revenue": revenue, "net_income": income},
        "balance_sheet_evidence": {"cash_and_equivalents": cash,
                                   "interest_bearing_debt": debt},
        "annual_cash_flow_evidence": flow,
        "indicative_valuation": {
            "market_cap_usd": round(market_cap, 2) if market_cap is not None else None,
            "enterprise_value_usd": round(enterprise_value, 2) if enterprise_value is not None else None,
            "price_to_earnings": _safe_ratio(market_cap, earnings) if annual_usable else None,
            "price_to_sales": _safe_ratio(market_cap, sales) if annual_usable else None,
            "fiscal_year_fcf_yield_percent": round(100 * fcf / market_cap, 4)
            if market_cap and fcf is not None else None,
        },
        "data_quality": {"price_usable": price_usable, "shares_recent": shares_usable,
                         "annual_periods_match": annual_match, "annual_financials_usable": annual_usable,
                         "balance_sheet_recent": balance_usable, "annual_fcf_usable": flow_usable,
                         "warnings": warnings},
        "valuation_verified": False, "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
        "note": "Indicative historical valuation, not a verified live quote or investment recommendation."
    }
