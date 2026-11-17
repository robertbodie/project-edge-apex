
"""EDGE Apex v0.9.5 — Read-only financial growth calculations.

Accepts normalized, SEC-sourced financial observations.
Does not fetch data, place orders, or generate investment advice.
"""
from datetime import date
from typing import Any


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _growth(current, previous):
    current = _number(current)
    previous = _number(previous)
    if current is None or previous is None or previous <= 0:
        return None
    return round(((current / previous) - 1) * 100, 2)


def _valid_observation(row):
    if not isinstance(row, dict):
        return False
    try:
        start = date.fromisoformat(row["period_start"])
        end = date.fromisoformat(row["period_end"])
        if start > end:
            return False
        return _number(row.get("value")) is not None
    except (KeyError, TypeError, ValueError):
        return False


def _comparable(current, previous):
    if not (_valid_observation(current) and
            _valid_observation(previous)):
        return False

    current_start = date.fromisoformat(current["period_start"])
    current_end = date.fromisoformat(current["period_end"])
    previous_start = date.fromisoformat(previous["period_start"])
    previous_end = date.fromisoformat(previous["period_end"])

    current_days = (current_end - current_start).days
    previous_days = (previous_end - previous_start).days

    return (
        abs(current_days - previous_days) <= 7
        and 350 <= (current_end - previous_end).days <= 380
    )


def _latest_yoy(observations):
    valid = [r for r in observations if _valid_observation(r)]
    valid.sort(key=lambda r: r["period_end"], reverse=True)

    for current in valid:
        previous = next(
            (r for r in valid
             if r is not current and _comparable(current, r)),
            None
        )
        if previous is None:
            continue

        return {
            "growth_percent": _growth(
                current["value"], previous["value"]
            ),
            "current": current,
            "previous": previous,
            "periods_comparable": True,
        }

    return {
        "growth_percent": None,
        "current": valid[0] if valid else None,
        "previous": None,
        "periods_comparable": False,
    }


def analyze_financial_growth(
    revenue_history: list[dict[str, Any]],
    income_history: list[dict[str, Any]],
    operating_cash_flow: dict | None = None,
    capital_expenditures: dict | None = None,
):
    revenue = _latest_yoy(revenue_history)
    earnings = _latest_yoy(income_history)

    free_cash_flow = None
    cash_flow_warning = None

    if operating_cash_flow and capital_expenditures:
        if (
            _valid_observation(operating_cash_flow)
            and _valid_observation(capital_expenditures)
            and operating_cash_flow["period_start"]
                == capital_expenditures["period_start"]
            and operating_cash_flow["period_end"]
                == capital_expenditures["period_end"]
        ):
            # Capex must be normalized to a positive cash outflow.
            capex = _number(capital_expenditures["value"])
            ocf = _number(operating_cash_flow["value"])

            if capex is not None and capex >= 0:
                free_cash_flow = round(ocf - capex, 2)
            else:
                cash_flow_warning = "capital_expenditure_sign_unverified"
        else:
            cash_flow_warning = "cash_flow_period_mismatch"
    else:
        cash_flow_warning = "cash_flow_data_missing"

    return {
        "version": "0.9.5",
        "revenue_yoy": revenue,
        "net_income_yoy": earnings,
        "operating_cash_flow": operating_cash_flow,
        "capital_expenditures": capital_expenditures,
        "free_cash_flow": free_cash_flow,
        "cash_flow_warning": cash_flow_warning,
        "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "note": (
            "Calculations require validated SEC observations. "
            "This module does not retrieve historical financial data."
        ),
    }
