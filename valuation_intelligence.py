
"""EDGE Apex v0.9.9 — Read-only valuation intelligence.

Standalone calculation module. No network requests, brokerage
orders, database writes, automated trading or buy/sell advice.

Inputs must be sourced and validated by an upstream pipeline.
Quarterly financial results must never be passed as annual totals.
"""
import datetime as dt
import math


def _positive(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def _nonnegative(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _date(value):
    try:
        return dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _timestamp(value):
    try:
        parsed = dt.datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(dt.timezone.utc)
    except (AttributeError, TypeError, ValueError):
        return None


def _ratio(numerator, denominator):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    result = numerator / denominator
    return round(result, 4) if math.isfinite(result) else None


def analyze_valuation(
    symbol,
    share_price=None,
    price_timestamp=None,
    price_source=None,
    shares_outstanding=None,
    shares_as_of=None,
    annual_revenue=None,
    annual_net_income=None,
    annual_free_cash_flow=None,
    financial_period_end=None,
    total_debt=None,
    cash_and_equivalents=None,
    balance_sheet_as_of=None,
    share_count_verified=False,
    financials_verified=False,
    cash_flow_verified=False,
    debt_verified=False,
):
    """Calculate indicative valuation multiples from supplied evidence.

    All monetary inputs are USD. Share count is actual shares,
    not millions or billions. Annual figures must cover twelve
    months. total_debt means interest-bearing debt, not total
    liabilities.
    """
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    warnings = []

    symbol = str(symbol).strip().upper()
    price = _positive(share_price)
    shares = _positive(shares_outstanding)
    revenue = _positive(annual_revenue)
    earnings = _positive(annual_net_income)
    fcf = _nonnegative(annual_free_cash_flow)
    debt = _nonnegative(total_debt)
    cash = _nonnegative(cash_and_equivalents)

    price_time = _timestamp(price_timestamp)
    shares_date = _date(shares_as_of)
    financial_date = _date(financial_period_end)
    balance_date = _date(balance_sheet_as_of)

    if price is None:
        warnings.append("valid_share_price_missing")
    if shares is None:
        warnings.append("valid_share_count_missing")
    if not price_source:
        warnings.append("price_source_missing")

    if price_time is None:
        warnings.append("price_timestamp_missing_or_invalid")
    else:
        age = (now - price_time).total_seconds()
        if age < 0 or age > 96 * 3600:
            warnings.append("price_outside_96_hour_window")

    if shares_date is None:
        warnings.append("share_count_date_missing")
    elif (today - shares_date).days not in range(0, 181):
        warnings.append("share_count_stale_or_future")

    if financial_date is None:
        warnings.append("financial_period_end_missing")
    elif (today - financial_date).days not in range(0, 501):
        warnings.append("annual_financials_stale_or_future")

    if balance_date is None:
        warnings.append("balance_sheet_date_missing")
    elif (today - balance_date).days not in range(0, 181):
        warnings.append("balance_sheet_stale_or_future")

    if not share_count_verified:
        warnings.append("share_count_unverified")
    if not financials_verified:
        warnings.append("annual_financials_unverified")
    if not cash_flow_verified:
        warnings.append("annual_cash_flow_unverified")
    if not debt_verified:
        warnings.append("interest_bearing_debt_unverified")

    if revenue is None:
        warnings.append("annual_revenue_missing")
    if earnings is None:
        warnings.append("positive_annual_earnings_unavailable")
    if fcf is None:
        warnings.append("nonnegative_annual_fcf_unavailable")
    if debt is None:
        warnings.append("total_interest_bearing_debt_missing")
    if cash is None:
        warnings.append("cash_and_equivalents_missing")

    price_ready = (
        price is not None
        and price_time is not None
        and price_source
        and 0 <= (now - price_time).total_seconds() <= 96 * 3600
    )
    shares_ready = (
        shares is not None
        and shares_date is not None
        and 0 <= (today - shares_date).days <= 180
        and share_count_verified
    )
    annual_ready = (
        financial_date is not None
        and 0 <= (today - financial_date).days <= 500
        and financials_verified
    )
    balance_ready = (
        balance_date is not None
        and 0 <= (today - balance_date).days <= 180
    )

    market_cap = (
        price * shares
        if price_ready and shares_ready else None
    )

    enterprise_value = (
        market_cap + debt - cash
        if market_cap is not None
        and debt is not None
        and cash is not None
        and balance_ready
        and debt_verified
        else None
    )

    pe = _ratio(
        market_cap, earnings
    ) if annual_ready else None

    ps = _ratio(
        market_cap, revenue
    ) if annual_ready else None

    fcf_yield = (
        round(fcf / market_cap * 100, 4)
        if market_cap is not None
        and fcf is not None
        and cash_flow_verified
        and annual_ready
        else None
    )

    # These are indicative calculations only. We do not yet
    # validate share-class coverage, corporate actions, or
    # alignment of annual financial and cash-flow intervals.
    return {
        "version": "0.9.9",
        "symbol": symbol,
        "valuation": {
            "market_cap_usd": (
                round(market_cap, 2)
                if market_cap is not None else None
            ),
            "enterprise_value_usd": (
                round(enterprise_value, 2)
                if enterprise_value is not None else None
            ),
            "price_to_earnings": pe,
            "price_to_sales": ps,
            "free_cash_flow_yield_percent": fcf_yield,
        },
        "price_evidence": {
            "price_usd": price,
            "source": price_source,
            "timestamp": price_timestamp,
        },
        "data_quality": {
            "warnings": list(dict.fromkeys(warnings)),
            "price_usable": bool(price_ready),
            "shares_usable": bool(shares_ready),
            "annual_financials_usable": bool(annual_ready),
            "balance_sheet_usable": bool(balance_ready),
        },
        "valuation_verified": False,
        "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "note": (
            "Indicative valuation only. Inputs require independent "
            "validation of reporting periods, share classes, "
            "corporate actions, and data provenance. "
            "No buy/sell recommendation."
        ),
    }
