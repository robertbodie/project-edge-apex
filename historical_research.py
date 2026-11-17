
"""EDGE Apex v0.9.7 — SEC historical research and cash-flow integrity.

Read-only. No brokerage orders, database writes, or investment advice.
"""
import datetime as dt
import math
import re

import httpx
from fastapi import APIRouter, HTTPException, Query

from company_research import SEC, TICKERS, _get, _headers
from financial_growth import analyze_financial_growth

router = APIRouter(prefix="/api/research", tags=["historical-research"])

CONCEPTS = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "SalesRevenueGoodsNet",
    ],
    "net_income": ["NetIncomeLoss"],
    "operating_cash_flow": [
        "NetCashProvidedByUsedInOperatingActivities"
    ],
    
"capital_expenditures": [
    "PaymentsToAcquirePropertyPlantAndEquipment",
    "PaymentsToAcquireProductiveAssets",
],

}

MAX_CASH_FLOW_AGE_DAYS = 180


def _records(facts, concepts):
    gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    today = dt.datetime.now(dt.timezone.utc).date()
    results = []

    for priority, concept in enumerate(concepts):
        rows = (
            (gaap.get(concept) or {}).get("units") or {}
        ).get("USD") or []

        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("form") not in ("10-Q", "10-K"):
                continue

            try:
                start = dt.date.fromisoformat(row["start"])
                end = dt.date.fromisoformat(row["end"])
                filed = dt.date.fromisoformat(row["filed"])
                value = float(row["val"])

                if not math.isfinite(value):
                    continue
                if start >= end or end > filed or filed > today:
                    continue

                days = (end - start).days
                if not 75 <= days <= 380:
                    continue

                results.append({
                    "value": value,
                    "unit": "USD",
                    "period_start": start.isoformat(),
                    "period_end": end.isoformat(),
                    "filed": filed.isoformat(),
                    "form": row["form"],
                    "concept": concept,
                    "fiscal_year": row.get("fy"),
                    "fiscal_period": row.get("fp"),
                    "frame": row.get("frame"),
                    "accession": row.get("accn"),
                    "_priority": priority,
                    "_days": days,
                })
            except (KeyError, ValueError, TypeError, OverflowError):
                continue

    # For identical periods, prefer the most recently filed fact.
    selected = {}
    for row in results:
        key = (row["period_start"], row["period_end"])
        previous = selected.get(key)

        if previous is None or (
            row["filed"], -row["_priority"]
        ) > (
            previous["filed"], -previous["_priority"]
        ):
            selected[key] = row

    return sorted(
        selected.values(),
        key=lambda r: (r["period_end"], r["filed"]),
        reverse=True,
    )


def _public(row):
    return {
        key: value
        for key, value in row.items()
        if not key.startswith("_")
    }


def _history(facts, concepts, period):
    rows = _records(facts, concepts)

    if period == "annual":
        return [
            _public(r) for r in rows
            if 330 <= r["_days"] <= 380
        ][:24]

    return [
        _public(r) for r in rows
        if 75 <= r["_days"] <= 105
    ][:24]


def _cash_flow_quarters(facts, concepts):
    """Extract standalone quarters and derive quarters from YTD data.

    Derivation requires matching fiscal-year start, compatible
    filing metadata, and consecutive cumulative reporting periods.
    """
    rows = _records(facts, concepts)
    quarters = []

    # Direct three-month facts.
    for row in rows:
        if 75 <= row["_days"] <= 105:
            item = _public(row)
            item["derivation"] = "direct_quarter"
            quarters.append(item)

    # SEC cash-flow statements often contain fiscal-year-to-date
    # totals. Subtract consecutive YTD periods within the same
    # fiscal year to obtain a standalone quarter.
    cumulative = [
        r for r in rows
        if 75 <= r["_days"] <= 300
    ]

    for current in cumulative:
        if not 160 <= current["_days"] <= 300:
            continue

        current_start = dt.date.fromisoformat(
            current["period_start"]
        )
        current_end = dt.date.fromisoformat(
            current["period_end"]
        )

        for previous in cumulative:
            if previous is current:
                continue

            if previous["period_start"] != current["period_start"]:
                continue

            if previous.get("concept") != current.get("concept"):
                continue

            if previous.get("fiscal_year") != current.get("fiscal_year"):
                continue

            previous_end = dt.date.fromisoformat(
                previous["period_end"]
            )
            quarter_days = (current_end - previous_end).days

            if not 75 <= quarter_days <= 105:
                continue

            # Both facts must be available by the current filing.
            if previous["filed"] > current["filed"]:
                continue

            item = _public(current)
            item.update({
                "value": current["value"] - previous["value"],
                "period_start": (
                    previous_end + dt.timedelta(days=1)
                ).isoformat(),
                "period_end": current["period_end"],
                "derivation": "ytd_difference",
                "derivation_sources": {
                    "current_ytd": _public(current),
                    "previous_ytd": _public(previous),
                },
            })
            quarters.append(item)

    # Deduplicate by standalone reporting interval.
    # Prefer directly reported quarter values when available.
    selected = {}

    for row in quarters:
        key = (row["period_start"], row["period_end"])
        old = selected.get(key)

        if old is None:
            selected[key] = row
            continue

        new_rank = (
            row["derivation"] == "direct_quarter",
            row["filed"],
        )
        old_rank = (
            old["derivation"] == "direct_quarter",
            old["filed"],
        )

        if new_rank > old_rank:
            selected[key] = row

    return sorted(
        selected.values(),
        key=lambda r: r["period_end"],
        reverse=True,
    )[:24]


def _cash_flow_history(facts, concepts, period):
    if period == "quarterly":
        return _cash_flow_quarters(facts, concepts)

    return _history(facts, concepts, "annual")


def _matching_cash_flow(ocf_history, capex_history):
    today = dt.datetime.now(dt.timezone.utc).date()

    for ocf in ocf_history:
        end = dt.date.fromisoformat(ocf["period_end"])
        age = (today - end).days

        if not 0 <= age <= MAX_CASH_FLOW_AGE_DAYS:
            continue

        for capex in capex_history:
            if (
                capex["period_start"] == ocf["period_start"]
                and capex["period_end"] == ocf["period_end"]
                and capex["value"] >= 0
            ):
                return ocf, capex

    return None, None


@router.get("/growth")
async def historical_growth(
    symbol: str = Query(..., min_length=1, max_length=15),
    period: str = Query(
        "quarterly",
        pattern="^(quarterly|annual)$",
    ),
):
    symbol = symbol.strip().upper()

    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")

    headers = _headers()

    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=True,
    ) as client:
        directory = await _get(client, TICKERS, headers)

        if not isinstance(directory, dict):
            raise HTTPException(
                502, "SEC ticker directory malformed"
            )

        match = next(
            (
                item for item in directory.values()
                if isinstance(item, dict)
                and str(item.get("ticker", "")).upper() == symbol
            ),
            None,
        )

        if not match:
            raise HTTPException(
                404, "Symbol not found in SEC directory"
            )

        cik = str(int(match["cik_str"])).zfill(10)

        facts = await _get(
            client,
            f"{SEC}/api/xbrl/companyfacts/CIK{cik}.json",
            headers,
        )

    if not isinstance(facts, dict):
        raise HTTPException(
            502, "SEC financial facts malformed"
        )

    histories = {}

    for name in ("revenue", "net_income"):
        histories[name] = _history(
            facts, CONCEPTS[name], period
        )

    for name in ("operating_cash_flow", "capital_expenditures"):
        histories[name] = _cash_flow_history(
            facts, CONCEPTS[name], period
        )

    ocf, capex = _matching_cash_flow(
        histories["operating_cash_flow"],
        histories["capital_expenditures"],
    )

    analysis = analyze_financial_growth(
        revenue_history=histories["revenue"],
        income_history=histories["net_income"],
        operating_cash_flow=ocf,
        capital_expenditures=capex,
    )

    # Make freshness failure explicit even when no matched
    # current cash-flow observations are available.
    if ocf is None or capex is None:
        analysis["free_cash_flow"] = None
        analysis["cash_flow_warning"] = (
            "recent_comparable_cash_flow_unavailable"
        )

    return {
        "version": "0.9.7",
        "symbol": symbol,
        "company": match.get("title"),
        "cik": cik,
        "source": "SEC EDGAR",
        "period": period,
        "retrieved_at_utc": dt.datetime.now(
            dt.timezone.utc
        ).isoformat(),
        "history": {
            name: rows[:8]
            for name, rows in histories.items()
        },
        "growth_analysis": analysis,
        "cash_flow_integrity": {
            "maximum_age_days": MAX_CASH_FLOW_AGE_DAYS,
            "matched_period": (
                {
                    "start": ocf["period_start"],
                    "end": ocf["period_end"],
                }
                if ocf and capex else None
            ),
            "operating_cash_flow_derivation": (
                ocf.get("derivation") if ocf else None
            ),
            "capital_expenditures_derivation": (
                capex.get("derivation") if capex else None
            ),
            "current_comparable_data_available": (
                ocf is not None and capex is not None
            ),
        },
        "data_limitations": [
            "SEC facts are not independently validated.",
            "Restated filings may change reported values.",
            "YTD subtraction requires additional filing review.",
            "Capital expenditures are assumed positive outflows.",
            "Missing values do not imply zero.",
            "No valuation or investment recommendation.",
        ],
        "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
    }
