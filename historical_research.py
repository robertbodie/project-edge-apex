
"""EDGE Apex v0.9.6 — SEC historical growth research.

Read-only. No trading, database writes, or investment recommendations.
"""
import datetime as dt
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
        "PaymentsToAcquirePropertyPlantAndEquipment"
    ],
}


def _history(facts, names, period="quarterly"):
    gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    today = dt.datetime.now(dt.timezone.utc).date()
    candidates = []

    for priority, concept in enumerate(names):
        records = (
            (gaap.get(concept) or {}).get("units") or {}
        ).get("USD") or []

        for row in records:
            if not isinstance(row, dict):
                continue
            if row.get("form") not in ("10-Q", "10-K"):
                continue
            if row.get("val") is None:
                continue

            try:
                start = dt.date.fromisoformat(row["start"])
                end = dt.date.fromisoformat(row["end"])
                filed = dt.date.fromisoformat(row["filed"])
                value = float(row["val"])
                days = (end - start).days

                if filed < end or end > today:
                    continue
                if period == "quarterly":
                    if not 75 <= days <= 105:
                        continue
                elif period == "annual":
                    if not 330 <= days <= 380:
                        continue
                else:
                    continue

                candidates.append({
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
                    "_priority": priority,
                })
            except (KeyError, ValueError, TypeError, OverflowError):
                continue

    # Deduplicate repeated filings and amendments for identical
    # reporting intervals. Prefer latest filing, then concept priority.
    selected = {}
    for row in candidates:
        key = (row["period_start"], row["period_end"])
        previous = selected.get(key)
        if previous is None or (
            row["filed"], -row["_priority"]
        ) > (
            previous["filed"], -previous["_priority"]
        ):
            selected[key] = row

    result = sorted(
        selected.values(),
        key=lambda r: (r["period_end"], r["filed"]),
        reverse=True,
    )
    return [
        {k: v for k, v in row.items() if not k.startswith("_")}
        for row in result[:24]
    ]


def _matching_cash_flow(ocf_history, capex_history):
    for ocf in ocf_history:
        capex = next(
            (
                row for row in capex_history
                if row["period_start"] == ocf["period_start"]
                and row["period_end"] == ocf["period_end"]
            ),
            None,
        )
        if capex is not None:
            return ocf, capex
    return None, None


@router.get("/growth")
async def historical_growth(
    symbol: str = Query(..., min_length=1, max_length=15),
    period: str = Query("quarterly", pattern="^(quarterly|annual)$"),
):
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")

    headers = _headers()

    async with httpx.AsyncClient(
        timeout=20.0, follow_redirects=True
    ) as client:
        directory = await _get(client, TICKERS, headers)

        if not isinstance(directory, dict):
            raise HTTPException(502, "SEC ticker directory malformed")

        match = next(
            (
                item for item in directory.values()
                if isinstance(item, dict)
                and str(item.get("ticker", "")).upper() == symbol
            ),
            None,
        )
        if not match:
            raise HTTPException(404, "Symbol not found in SEC directory")

        cik = str(int(match["cik_str"])).zfill(10)
        facts = await _get(
            client,
            f"{SEC}/api/xbrl/companyfacts/CIK{cik}.json",
            headers,
        )

    if not isinstance(facts, dict):
        raise HTTPException(502, "SEC financial facts malformed")

    histories = {
        name: _history(facts, concepts, period)
        for name, concepts in CONCEPTS.items()
    }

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

    return {
        "version": "0.9.6",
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
        "data_limitations": [
            "SEC company facts are not independently validated.",
            "Historical records can include amended or restated figures.",
            "Year-over-year comparisons require matching durations.",
            "Capital expenditure values are treated as positive outflows.",
            "Missing values do not imply zero.",
            "No live pricing, valuation, or portfolio analysis.",
        ],
        "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
    }
