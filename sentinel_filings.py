"""Read-only SEC EDGAR recent public filings research.

Requires SEC_USER_AGENT configured as an identifiable contact string.
SEC filings are historical disclosures, not real-time insider knowledge.
"""
import os
import re
import logging
from datetime import date, timedelta
from urllib.parse import quote
import httpx
from fastapi import APIRouter, HTTPException, Query

router = APIRouter(prefix="/api/sentinel", tags=["sentinel"])
log = logging.getLogger("edge-apex.sec")
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
RELEVANT_FORMS = {"8-K", "10-Q", "10-K", "4", "13D", "13G", "SC 13D", "SC 13G"}
TICKER_PATTERN = re.compile(r"^[A-Z]{1,5}(?:[.-][A-Z])?$")


def extract_recent_filings(submission, ticker, *, today=None, max_items=15):
    """Extract dated, attributable public disclosures without sentiment inference."""
    today = today or date.today()
    recent = submission.get("filings", {}).get("recent", {})
    keys = ("form", "filingDate", "accessionNumber", "primaryDocument")
    if any(not isinstance(recent.get(key), list) for key in keys):
        raise ValueError("Invalid SEC submission")
    out = []
    for form, filed, accession, document in zip(*(recent[k] for k in keys)):
        if form not in RELEVANT_FORMS:
            continue
        try:
            filed_date = date.fromisoformat(filed)
        except (TypeError, ValueError):
            continue
        if filed_date > today or filed_date < today - timedelta(days=90):
            continue
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", str(accession)):
            continue
        if not isinstance(document, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,150}", document):
            continue
        cik = submission.get("cik")
        try:
            cik_number = int(cik)
        except (TypeError, ValueError):
            continue
        url = (f"https://www.sec.gov/Archives/edgar/data/{cik_number}/"
               f"{accession.replace('-', '')}/{quote(document)}")
        out.append({"ticker": ticker, "form": form, "filed_at": filed,
                    "accession": accession, "document_url": url,
                    "source": "SEC EDGAR public filing",
                    "interpretation": "filing_disclosure_not_a_buy_sell_signal"})
        if len(out) >= max_items:
            break
    return out


@router.get("/filings")
async def filings(ticker: str = Query(min_length=1, max_length=7)):
    symbol = ticker.upper().strip()
    if not TICKER_PATTERN.fullmatch(symbol):
        raise HTTPException(422, "Invalid ticker")
    agent = os.getenv("SEC_USER_AGENT", "").strip()
    if not agent or "@" not in agent:
        raise HTTPException(503, "SEC filing research requires an identifiable SEC_USER_AGENT")
    headers = {"User-Agent": agent, "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=12, headers=headers, follow_redirects=False) as client:
            response = await client.get(SEC_TICKERS)
            response.raise_for_status()
            entries = response.json()
            if not isinstance(entries, dict):
                raise ValueError("Invalid SEC ticker directory")
            match = next((item for item in entries.values()
                          if isinstance(item, dict) and str(item.get("ticker", "")).upper() == symbol), None)
            if match is None:
                raise HTTPException(404, "Ticker not found in SEC directory")
            cik = int(match["cik_str"])
            response = await client.get(SEC_SUBMISSIONS.format(cik=cik))
            response.raise_for_status()
            submission = response.json()
        if int(submission.get("cik", -1)) != cik:
            raise ValueError("SEC CIK mismatch")
        items = extract_recent_filings(submission, symbol)
        return {"ticker": symbol, "company": str(match.get("title", "")),
                "cik": cik, "filings": items, "count": len(items),
                "source": "SEC EDGAR", "lookback_days": 90,
                "read_only": True, "trading_enabled": False,
                "note": "Public filings may be delayed. Form 4 does not prove intent or predict returns."}
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        log.warning("SEC filing research unavailable for %s", symbol)
        raise HTTPException(503, "SEC filing data temporarily unavailable")
