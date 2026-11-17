"""EDGE Apex v1.2.0 — cached SEC company research, read-only.

Process-local bounded TTL cache of successful SEC JSON responses. No database writes.
SEC XBRL facts are issuer-reported, not independently audited by EDGE.
"""
import asyncio
import datetime as dt
import math
import os
import re
import time
from collections import OrderedDict

import httpx
from fastapi import APIRouter, HTTPException, Query

router = APIRouter(prefix="/api/research", tags=["company-research"])
SEC = "https://data.sec.gov"
TICKERS = "https://www.sec.gov/files/company_tickers.json"
DURATION_CONCEPTS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax",
                "Revenues", "SalesRevenueNet", "SalesRevenueGoodsNet"],
    "net_income": ["NetIncomeLoss"],
}
INSTANT_CONCEPTS = {
    "total_assets": ["Assets"],
    "total_liabilities": ["Liabilities"],
    "cash_and_equivalents": ["CashAndCashEquivalentsAtCarryingValue"],
}
MAX_AGE = {"quarterly": 180, "annual": 500, "instant": 180}

# SEC filing information changes over time. Cache entries expire and are never
# used as stale fallbacks when the SEC cannot be reached.
_CACHE_TTL = {"directory": 86400, "submissions": 300, "facts": 900}
_CACHE_LIMIT = 32
_cache = OrderedDict()
_locks = {}
_locks_guard = asyncio.Lock()


def _headers():
    agent = os.getenv("SEC_USER_AGENT", "").strip()
    if not agent or "@" not in agent or " " not in agent:
        raise HTTPException(503, "Configure SEC_USER_AGENT with organization and contact email")
    return {"User-Agent": agent, "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate"}


async def _get(client, url, headers):
    """Fetch SEC JSON, reusing successful results within their TTL.

    Signature preserved for callers in other EDGE modules. Locking avoids
    duplicate in-flight fetches of the same URL within one worker process.
    """
    if url == TICKERS:
        kind = "directory"
    elif re.fullmatch(r"https://data\.sec\.gov/submissions/CIK\d{10}\.json", url):
        kind = "submissions"
    elif re.fullmatch(r"https://data\.sec\.gov/api/xbrl/companyfacts/CIK\d{10}\.json", url):
        kind = "facts"
    else:
        kind = None  # Do not cache unknown URLs or filing documents.

    if kind is None:
        return await _request_json(client, url, headers)

    now = time.monotonic()
    entry = _cache.get(url)
    if entry and entry[0] > now:
        _cache.move_to_end(url)
        return entry[1]

    async with _locks_guard:
        lock = _locks.setdefault(url, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        entry = _cache.get(url)
        if entry and entry[0] > now:
            _cache.move_to_end(url)
            return entry[1]
        payload = await _request_json(client, url, headers)
        # Store only successful JSON; failed calls must remain visible.
        _cache[url] = (time.monotonic() + _CACHE_TTL[kind], payload)
        _cache.move_to_end(url)
        while len(_cache) > _CACHE_LIMIT:
            expired_url, _ = _cache.popitem(last=False)
            # Locks are retained to avoid races with waiting callers.
        return payload


async def _request_json(client, url, headers):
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
    for i, form in enumerate(recent.get("form") or []):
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


def _collect(facts, names, kind):
    gaap = (facts.get("facts") or {}).get("us-gaap") or {}
    result = []
    for priority, name in enumerate(names):
        records = ((gaap.get(name) or {}).get("units") or {}).get("USD") or []
        for row in records:
            if not isinstance(row, dict) or row.get("form") not in ("10-K", "10-Q"):
                continue
            if row.get("val") is None or not row.get("filed") or not row.get("end"):
                continue
            try:
                end = dt.date.fromisoformat(row["end"])
                filed = dt.date.fromisoformat(row["filed"])
                value = float(row["val"])
                if not math.isfinite(value):
                    continue
                start = None
                if kind != "instant":
                    if not row.get("start"):
                        continue
                    start = dt.date.fromisoformat(row["start"])
                    days = (end - start).days
                    if kind == "quarterly" and not 75 <= days <= 105:
                        continue
                    if kind == "annual" and not 330 <= days <= 380:
                        continue
                elif row.get("start"):
                    continue
                if filed < end or end > dt.datetime.now(dt.timezone.utc).date():
                    continue
                result.append({
                    "value": row["val"], "unit": "USD",
                    "period_start": start.isoformat() if start else None,
                    "period_end": end.isoformat(), "filed": filed.isoformat(),
                    "form": row["form"], "concept": name, "period_type": kind,
                    "fiscal_year": row.get("fy"), "fiscal_period": row.get("fp"),
                    "frame": row.get("frame"), "_priority": priority,
                })
            except (ValueError, TypeError, OverflowError):
                continue
    return result


def _select(records):
    if not records:
        return None
    selected = max(records, key=lambda r: (
        r["period_end"], r["filed"], -r["_priority"]))
    return {k: v for k, v in selected.items() if not k.startswith("_")}


def _metrics(facts):
    result = {}
    for name, concepts in DURATION_CONCEPTS.items():
        result[name] = {
            "quarterly": _select(_collect(facts, concepts, "quarterly")),
            "annual": _select(_collect(facts, concepts, "annual")),
        }
    for name, concepts in INSTANT_CONCEPTS.items():
        result[name] = {
            "instant": _select(_collect(facts, concepts, "instant")),
        }
    return result


def _quality(metrics):
    today = dt.datetime.now(dt.timezone.utc).date()
    warnings = []
    missing = []
    stale = []
    for name, periods in metrics.items():
        for kind, fact in periods.items():
            label = f"{name}.{kind}"
            if fact is None:
                missing.append(label)
                warnings.append(f"missing:{label}")
                continue
            age = (today - dt.date.fromisoformat(fact["period_end"])).days
            if age > MAX_AGE[kind]:
                stale.append(label)
                warnings.append(f"stale:{label}:{age}d")
            if fact["form"] == "10-Q" and kind == "annual":
                warnings.append(f"unexpected_form:{label}")
            if fact["form"] == "10-K" and kind == "quarterly":
                warnings.append(f"quarter_in_annual_filing:{label}")
    for kind in ("quarterly", "annual"):
        revenue = metrics["revenue"][kind]
        income = metrics["net_income"][kind]
        if revenue and income and revenue["period_end"] != income["period_end"]:
            warnings.append(f"period_mismatch:revenue_vs_net_income:{kind}")
    assets = metrics["total_assets"]["instant"]
    liabilities = metrics["total_liabilities"]["instant"]
    if assets and liabilities and assets["period_end"] != liabilities["period_end"]:
        warnings.append("period_mismatch:assets_vs_liabilities")
    if assets and liabilities and assets["period_end"] == liabilities["period_end"]:
        if assets["value"] < 0 or liabilities["value"] < 0:
            warnings.append("negative_balance_sheet_value")
        if liabilities["value"] > assets["value"]:
            warnings.append("liabilities_exceed_assets_review")
    ready = not warnings
    return warnings, missing, stale, ready


@router.get("/company")
async def company_research(symbol: str = Query(..., min_length=1, max_length=15)):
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
    metrics = _metrics(facts)
    warnings, missing, stale, ready = _quality(metrics)
    legacy = {}
    for name, periods in metrics.items():
        if "instant" in periods:
            legacy[name] = periods["instant"]
        else:
            legacy[name] = periods["quarterly"] or periods["annual"]
    return {
        "version": "0.9.2", "symbol": symbol,
        "company": submissions.get("name") or match.get("title"),
        "cik": cik, "source": "SEC EDGAR",
        "retrieved_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "filings": _recent_filings(submissions, cik),
        "financial_facts": legacy,
        "financial_periods": metrics,
        "missing_metrics": missing,
        "data_quality": {"status": "period_checks_passed" if ready else "review_required",
                         "warnings": warnings, "stale_metrics": stale,
                         "quarterly_max_age_days": 180, "annual_max_age_days": 500},
        "research_status": "partial_sec_research",
        "fundamentals_verified": False,
        "valuation_verified": False, "news_verified": False,
        "portfolio_verified": False, "investment_score": None,
        "decision": "WAIT_FOR_RESEARCH", "read_only": True,
        "trading_enabled": False, "autopilot_enabled": False,
        "note": "SEC-reported facts are not independently validated. Quarter and annual figures are separate. No live valuation, news, or investment recommendation."
    }


from investment_scoring import evaluate_fundamentals


@router.get("/fundamentals")
async def fundamentals_analysis(symbol: str = Query(..., min_length=1, max_length=15)):
    research = await company_research(symbol)
    analysis = evaluate_fundamentals(research)
    return {
        "version": "0.9.4",
        "symbol": research["symbol"],
        "company": research["company"],
        "source": research["source"],
        "retrieved_at_utc": research["retrieved_at_utc"],
        "financial_periods": research["financial_periods"],
        "data_quality": research["data_quality"],
        "fundamentals_analysis": analysis,
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "decision": "WAIT_FOR_RESEARCH",
    }
