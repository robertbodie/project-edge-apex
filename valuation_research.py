"""EDGE Apex v1.2.3 — reliability-focused integrated, read-only indicative valuation.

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
from evidence_quality import assess_valuation_evidence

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



def _ttm(facts, concepts, *, capex=False):
    """FY + latest YTD - prior-year comparable YTD, same SEC concept.

    Requires a full-year observation and two comparable YTD periods.
    No arbitrary sum of four quarterly SEC frames.
    """
    today = dt.datetime.now(UTC).date()
    for concept in concepts:
        rows = []
        for row in (((facts.get("facts") or {}).get("us-gaap") or {})
                    .get(concept, {}).get("units", {}).get("USD", [])):
            if not isinstance(row, dict) or row.get("form") not in ("10-Q", "10-K"):
                continue
            start, end, filed = (_date(row.get(k)) for k in ("start", "end", "filed"))
            value = _number(row.get("val"))
            if not all((start, end, filed)) or value is None:
                continue
            if start >= end or end > filed or filed > today:
                continue
            days = (end - start).days
            if 75 <= days <= 380:
                rows.append({"value": value, "period_start": start.isoformat(),
                             "period_end": end.isoformat(), "filed": filed.isoformat(),
                             "accession": row.get("accn"), "concept": concept,
                             "form": row.get("form"), "days": days})
        annual = sorted((r for r in rows if 330 <= r["days"] <= 380),
                        key=lambda r: (r["period_end"], r["filed"]), reverse=True)
        if not annual:
            continue
        fy = annual[0]
        fy_start = _date(fy["period_start"])
        fy_end = _date(fy["period_end"])
        if not 0 <= (today - fy_end).days <= 500:
            continue
        ytd = [r for r in rows if 105 < r["days"] < 330 and
               _date(r["period_end"]) > fy_end]
        ytd.sort(key=lambda r: (r["period_end"], r["filed"]), reverse=True)
        for current in ytd:
            cs, ce = _date(current["period_start"]), _date(current["period_end"])
            if not 0 <= (today - ce).days <= 180:
                continue
            # Current YTD begins immediately after the annual fiscal year.
            if (cs - fy_end).days != 1:
                continue
            prior = [r for r in rows if r is not current and
                     abs(r["days"] - current["days"]) <= 7 and
                     350 <= (ce - _date(r["period_end"])).days <= 380 and
                     abs((_date(r["period_start"]) - fy_start).days) <= 7 and
                     _date(r["period_end"]) <= fy_end]
            if not prior:
                continue
            prior.sort(key=lambda r: (r["period_end"], r["filed"]), reverse=True)
            prev = prior[0]
            result = fy["value"] + current["value"] - prev["value"]
            if not math.isfinite(result) or (capex and result < 0):
                continue
            return {"value": round(result, 2), "concept": concept,
                    "method": "annual_plus_current_ytd_minus_prior_ytd",
                    "period_end": current["period_end"],
                    "components": {"annual": fy, "current_ytd": current,
                                   "prior_ytd": prev},
                    "warning": "ytd_and_restated_filing_basis_not_independently_verified"}
    return {"value": None, "method": "unavailable", "components": None,
            "warning": "matching_ttm_observations_unavailable"}


def _ttm_financials(facts, revenue_concept, income_concept):
    revenue = _ttm(facts, (revenue_concept,)) if revenue_concept else {"value": None}
    income = _ttm(facts, (income_concept,)) if income_concept else {"value": None}
    return {"revenue": revenue, "net_income": income}


def _ttm_cash_flow(facts):
    ocf = _ttm(facts, OCF)
    # Never combine different capex concepts across FY and YTD.
    capex = _ttm(facts, CAPEX, capex=True)
    matched = bool(ocf.get("value") is not None and capex.get("value") is not None
                   and ocf.get("period_end") == capex.get("period_end"))
    fcf = round(ocf["value"] - capex["value"], 2) if matched else None
    return {"operating_cash_flow": ocf, "capital_expenditures": capex,
            "free_cash_flow_usd": fcf, "periods_match": matched,
            "warning": ("productive_assets_scope_broader_than_ppe" if matched and
                        capex["concept"] == "PaymentsToAcquireProductiveAssets" else
                        None if matched else "ttm_cash_flow_period_or_concept_unavailable")}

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
    """Public endpoint: independently fetch and validate its own market evidence."""
    return await _valuation_research(symbol)


async def _valuation_research(symbol: str, *, market_snapshot=None):
    """Internal shared-snapshot entry point for the narrative pipeline.

    A shared snapshot is accepted only when its identity, feed, timeframe,
    adjustment, and ordered candle timestamps match our expected contract.
    Public valuation requests always fetch their own market evidence.
    """
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")

    research = await company_research(symbol)
    market = None
    if isinstance(market_snapshot, dict):
        shared_bars = market_snapshot.get("bars")
        if (market_snapshot.get("symbol") == symbol
                and market_snapshot.get("timeframe") == "1Day"
                and market_snapshot.get("feed") == "iex"
                and market_snapshot.get("adjustment") == "raw"
                and isinstance(shared_bars, list) and shared_bars
                and all(isinstance(item, dict) and isinstance(item.get("timestamp"), str)
                        for item in shared_bars)
                and all(shared_bars[i]["timestamp"] <= shared_bars[i + 1]["timestamp"]
                        for i in range(len(shared_bars) - 1))):
            market = market_snapshot
    if market is None:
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
    price_usable = bool(price and price_age_hours is not None and 0 <= price_age_hours <= 168)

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
    ttm_flow = _ttm_cash_flow(facts)
    ttm_financials = _ttm_financials(
        facts, revenue.get("concept") if revenue else None,
        income.get("concept") if income else None)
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
                "daily_bar_timestamp_is_session_label_not_trade_time",
                "historical_price_corporate_action_adjustment_raw",
                "sec_share_classes_and_corporate_actions_not_independently_verified",
                "debt_scope_not_independently_verified",
                "annual_fcf_is_fiscal_year_not_ttm"]
    if ttm_flow["free_cash_flow_usd"] is None: warnings.append("ttm_fcf_unavailable")
    if ttm_financials["revenue"].get("value") is None: warnings.append("ttm_revenue_unavailable")
    if ttm_financials["net_income"].get("value") is None: warnings.append("ttm_income_unavailable")
    if not price_usable: warnings.append("price_missing_or_older_than_7_calendar_days")
    if not shares_usable: warnings.append("shares_missing_or_older_than_180_days")
    if not annual_usable: warnings.append("annual_financials_missing_mismatched_or_stale")
    if not balance_usable: warnings.append("balance_sheet_missing_or_stale")
    if not flow_usable: warnings.append("matching_annual_cash_flow_missing_or_stale")
    if debt["warning"]: warnings.append(debt["warning"])
    if flow["warning"]: warnings.append(flow["warning"])
    if flow["operating_cash_flow"] and revenue and flow["operating_cash_flow"]["period_end"] != revenue.get("period_end"):
        warnings.append("fcf_and_revenue_different_fiscal_years")

    result = {
        "version": "0.9.13", "symbol": symbol, "company": research.get("company"),
        "cik": cik, "retrieved_at_utc": now.isoformat(),
        "market_evidence": {"reference_price_usd": price, "timestamp": stamp,
                            "price_age_hours": price_age_hours, "provider": "alpaca",
                            "feed": market.get("feed"), "timeframe": "1Day",
                            "adjustment": market.get("adjustment"), "is_live_quote": False,
                            "price_basis": "historical_iex_daily_bar_close",
                            "timestamp_semantics": "daily_session_label_not_execution_timestamp",
                            "freshness_limit_calendar_days": 7},
        "share_count_evidence": shares,
        "annual_financial_evidence": {"revenue": revenue, "net_income": income},
        "balance_sheet_evidence": {"cash_and_equivalents": cash,
                                   "interest_bearing_debt": debt},
        "annual_cash_flow_evidence": flow,
        "ttm_cash_flow_evidence": ttm_flow,
        "ttm_financial_evidence": ttm_financials,
        "indicative_valuation": {
            "market_cap_usd": round(market_cap, 2) if market_cap is not None else None,
            "enterprise_value_usd": round(enterprise_value, 2) if enterprise_value is not None else None,
            "price_to_earnings": _safe_ratio(market_cap, earnings) if annual_usable else None,
            "price_to_sales": _safe_ratio(market_cap, sales) if annual_usable else None,
            "fiscal_year_fcf_yield_percent": round(100 * fcf / market_cap, 4)
            if market_cap and fcf is not None else None,
            "ttm_fcf_yield_percent": round(100 * ttm_flow["free_cash_flow_usd"] / market_cap, 4)
            if market_cap and ttm_flow["free_cash_flow_usd"] is not None else None,
            "ttm_price_to_sales": _safe_ratio(market_cap, ttm_financials["revenue"].get("value")),
            "ttm_price_to_earnings": _safe_ratio(market_cap, ttm_financials["net_income"].get("value")),
        },
        "data_quality": {"price_usable": price_usable, "shares_recent": shares_usable,
                         "annual_periods_match": annual_match, "annual_financials_usable": annual_usable,
                         "balance_sheet_recent": balance_usable, "annual_fcf_usable": flow_usable,
                         "ttm_fcf_available": ttm_flow["free_cash_flow_usd"] is not None,
                         "warnings": warnings},
        "valuation_verified": False, "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
        "note": "Indicative historical valuation. TTM uses SEC FY+YTD-prior YTD, subject to filing and concept comparability. Not a verified live quote or investment recommendation."
    }

    result["evidence_quality_gate"] = assess_valuation_evidence(result)
    result["data_quality"]["warnings"] = list(dict.fromkeys(
        result["data_quality"]["warnings"] + [w["code"] for w in result["evidence_quality_gate"]["source_warnings"]]))
    return result
