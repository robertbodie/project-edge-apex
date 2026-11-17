"""EDGE Apex v0.9.3: provisional fundamentals diagnostics, read-only.

Consumes the financial_periods/data_quality structure from SEC research v0.9.2.
No network requests, orders, database writes, or investment recommendations.
"""
import datetime as dt
import math

MAX_QUARTER_AGE_DAYS = 180
MAX_BALANCE_AGE_DAYS = 180


def _number(fact):
    if not isinstance(fact, dict):
        return None
    value = fact.get("value")
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _fact(periods, metric, kind):
    item = periods.get(metric)
    if not isinstance(item, dict):
        return None
    fact = item.get(kind)
    return fact if isinstance(fact, dict) else None


def _current(fact, max_age, today):
    if not fact:
        return False
    try:
        end = dt.date.fromisoformat(fact["period_end"])
        filed = dt.date.fromisoformat(fact["filed"])
    except (KeyError, ValueError, TypeError):
        return False
    return end <= filed <= today and 0 <= (today - end).days <= max_age


def evaluate_fundamentals(research, today=None):
    """Return limited diagnostics from a SEC research response.

    Scores measure only selected accounting ratios; they do NOT measure
    valuation, growth, future returns, or whether to buy or sell.
    """
    today = today or dt.datetime.now(dt.timezone.utc).date()
    if not isinstance(research, dict):
        raise ValueError("research must be a dictionary")
    periods = research.get("financial_periods")
    quality = research.get("data_quality")
    if not isinstance(periods, dict) or not isinstance(quality, dict):
        raise ValueError("Expected SEC research v0.9.2 financial_periods and data_quality")

    warnings = []
    if quality.get("status") != "period_checks_passed" or quality.get("warnings"):
        warnings.append("source_data_quality_requires_review")

    revenue = _fact(periods, "revenue", "quarterly")
    income = _fact(periods, "net_income", "quarterly")
    assets = _fact(periods, "total_assets", "instant")
    liabilities = _fact(periods, "total_liabilities", "instant")
    cash = _fact(periods, "cash_and_equivalents", "instant")

    margin = leverage = cash_ratio = None
    if (revenue and income and revenue.get("period_start") == income.get("period_start")
            and revenue.get("period_end") == income.get("period_end")
            and _current(revenue, MAX_QUARTER_AGE_DAYS, today)
            and _current(income, MAX_QUARTER_AGE_DAYS, today)):
        rev, inc = _number(revenue), _number(income)
        if rev is not None and rev > 0 and inc is not None:
            margin = round(inc / rev, 4)
    if margin is None:
        warnings.append("quarterly_net_margin_unavailable_or_incomparable")

    if (assets and liabilities and assets.get("period_end") == liabilities.get("period_end")
            and _current(assets, MAX_BALANCE_AGE_DAYS, today)
            and _current(liabilities, MAX_BALANCE_AGE_DAYS, today)):
        a, l = _number(assets), _number(liabilities)
        if a is not None and a > 0 and l is not None and l >= 0:
            leverage = round(l / a, 4)
    if leverage is None:
        warnings.append("liabilities_to_assets_unavailable_or_incomparable")

    if (assets and cash and assets.get("period_end") == cash.get("period_end")
            and _current(assets, MAX_BALANCE_AGE_DAYS, today)
            and _current(cash, MAX_BALANCE_AGE_DAYS, today)):
        a, c = _number(assets), _number(cash)
        if a is not None and a > 0 and c is not None and c >= 0:
            cash_ratio = round(c / a, 4)
    if cash_ratio is None:
        warnings.append("cash_to_assets_unavailable_or_incomparable")

    # No universal scoring formula is valid across banks, insurers, REITs,
    # pre-revenue firms, and operating companies. Do not fabricate one.
    return {
        "version": "0.9.3",
        "symbol": research.get("symbol"),
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "metrics": {
            "quarterly_net_profit_margin": margin,
            "liabilities_to_assets": leverage,
            "cash_to_assets": cash_ratio,
        },
        "available_metric_count": sum(v is not None for v in (margin, leverage, cash_ratio)),
        "warnings": warnings,
        "fundamentals_score": None,
        "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH",
        "missing_research": ["historical_growth", "cash_flow", "valuation", "current_price",
                             "sector_comparables", "news_and_catalysts", "portfolio_context"],
        "note": "Descriptive accounting ratios only; no sector normalization, growth or valuation. No buy/sell recommendation.",
    }
