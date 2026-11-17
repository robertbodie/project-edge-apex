"""EDGE Apex v0.9.1: SEC company research, read-only and evidence-first."""
import datetime as dt
import os
import re

import httpx
from fastapi import APIRouter, HTTPException, Query

router = APIRouter(prefix="/api/research", tags=["company-research"])
SEC = "https://data.sec.gov"
TICKERS = "https://www.sec.gov/files/company_tickers.json"


def _headers():
    agent = os.getenv("SEC_USER_AGENT", "").strip()
    # SEC requires an identifying organization and contact address.
    if not agent or "@" not in agent or " " not in agent:
        raise HTTPException(503, "Configure SEC_USER_AGENT with organization and contact email")
    return {"User-Agent": agent, "Accept": "application/json", "Accept-Encoding": "gzip, deflate"}


async def _get(client, url, headers):
    try:
        response = await client.get(url, headers=headers)
    except httpx.RequestError:
        raise HTTPException(503, "SEC data service unreachable")
    if response.status_code in (403, 429):
        raise HTTPException(503, "SEC access restricted; check User-Agent or retry later")
    if response.status_code != 200:
        raise HTTPException(502, f"SEC data request failed (HTTP {response.status_code})")
    try:
        return response.json()
    except ValueError:
        raise HTTPException(502, "SEC returned invalid JSON")


def _recent_filings(submissions, cik):
    recent = (submissions.get("filings") or {}).get("recent") or {}
    result = []
    forms = recent.get("form") or []
    for i, form in enumerate(forms):
        if form not in ("10-K", "10-Q", "8-K", "20-F", "6-K"):
            continue
        try:
            accession = recent["accessionNumber"][i]
            document = recent["primaryDocument"][i]
            date = recent["filingDate"][i]
            if not re.fullmatch(r"[0-9-]+", accession):
                continue
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", document):
                continue
            url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                   f"{accession.replace('-', '')}/{document}")
            result.append({"form": form, "filed": date, "url": url})
        except (IndexError, KeyError, TypeError, ValueError):
            continue
        if len(result) == 8:
            break
    return result


def _latest_fact(facts, names, unit="USD"):
    gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    for name in names:
        concept = gaap.get(name) or {}
        records = (concept.get("units") or {}).get(unit) or []
        eligible = []
        for row in records:
            if not isinstance(row, dict):
                continue
            if row.get("form") not in ("10-K", "10-Q"):
                continue
            if row.get("val") is None or not row.get("filed") or not row.get("end"):
                continue
            # Instant balance-sheet facts have no start; duration facts require
            # an annual or quarterly interval to avoid YTD/quarter mixing.
            start = row.get("start")
            if start:
                try:
                    days = (dt.date.fromisoformat(row["end"]) -
                            dt.date.fromisoformat(start)).days
                except ValueError:
                    continue
                if not (75 <= days <= 105 or 330 <= days <= 380):
                    continue
            eligible.append(row)
        if eligible:
            row = max(eligible, key=lambda r: (r["end"], r["filed"]))
            return {"value": row["val"], "unit": unit, "period_end": row["end"],
                    "filed": row["filed"], "form": row["form"],
                    "concept": name, "period_type": "duration" if row.get("start") else "instant",
                    "period_start": row.get("start")}
    return None


@router.get("/company")
async def company_research(symbol: str = Query(..., min_length=1, max_length=15)):
    """Read SEC filings and XBRL facts; no brokerage calls or trade execution."""
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.-]+", symbol):
        raise HTTPException(422, "Invalid ticker symbol")
    headers = _headers()
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        directory = await _get(client, TICKERS, headers)
        if not isinstance(directory, dict):
            raise HTTPException(502, "SEC ticker directory malformed")
        match = next((r for r in directory.values() if isinstance(r, dict)
                      and str(r.get("ticker", "")).upper() == symbol), None)
        if not match:
            raise HTTPException(404, "Symbol not found in SEC ticker directory")
        cik = str(int(match["cik_str"])).zfill(10)
        submissions = await _get(client, f"{SEC}/submissions/CIK{cik}.json", headers)
        facts = await _get(client, f"{SEC}/api/xbrl/companyfacts/CIK{cik}.json", headers)
    if not isinstance(submissions, dict) or not isinstance(facts, dict):
        raise HTTPException(502, "SEC company response malformed")
    metrics = {
        "revenue": _latest_fact(facts, ["RevenueFromContractWithCustomerExcludingAssessedTax",
                                         "Revenues", "SalesRevenueNet"]),
        "net_income": _latest_fact(facts, ["NetIncomeLoss"]),
        "total_assets": _latest_fact(facts, ["Assets"]),
        "total_liabilities": _latest_fact(facts, ["Liabilities"]),
        "cash_and_equivalents": _latest_fact(facts, ["CashAndCashEquivalentsAtCarryingValue"]),
    }
    return {
        "version": "0.9.1", "symbol": symbol,
        "company": submissions.get("name") or match.get("title"),
        "cik": cik, "source": "SEC EDGAR",
        "retrieved_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "filings": _recent_filings(submissions, cik),
        "financial_facts": metrics,
        "missing_metrics": [k for k, v in metrics.items() if v is None],
        "research_status": "partial_sec_research",
        "valuation_verified": False, "news_verified": False,
        "portfolio_verified": False, "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
        "note": "SEC-reported facts only; different metrics may cover different periods. "
                "No valuation, live pricing, news, or investment recommendation."
    }
