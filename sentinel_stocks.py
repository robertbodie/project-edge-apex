"""Scheduled, persisted, read-only stock candidate discovery."""
import logging
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Query
from sentinel_history import connection
from liquidity_first_discovery import discover_liquidity
from sentinel_filings import filings as lookup_filings
from sentinel_ai_briefs import enrich_with_ai
from sentinel_insiders import summarize_insider_filings
from sentinel_form4_fetch import enrich_insider_transactions

router = APIRouter(prefix="/api/sentinel", tags=["sentinel"])
log = logging.getLogger("edge-apex.sentinel-stocks")


def initialize():
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS public.sentinel_stock_scans (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                payload JSONB NOT NULL
            )""")
            cur.execute("""CREATE INDEX IF NOT EXISTS sentinel_stock_scans_recent
                ON public.sentinel_stock_scans (recorded_at DESC, id DESC)""")


def summarize(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("ranked_candidates"), list):
        raise ValueError("Invalid stock discovery payload")
    items = []
    for x in payload["ranked_candidates"][:24]:
        if not isinstance(x, dict) or not isinstance(x.get("symbol"), str):
            continue
        items.append({
            "symbol": x["symbol"], "stage": x.get("stage"),
            "as_of": x.get("as_of"), "indicators": x.get("indicators"),
            "distance_to_resistance_percent": x.get("distance_to_resistance_percent"),
            "conditions_met": x.get("conditions_met"),
            "conditions_total": x.get("conditions_total"),
            "existing_breakout_strategy": x.get("existing_breakout_strategy"),
        })
    return {
        "candidates": items,
        "analyzed_count": payload.get("analyzed_count", 0),
        "candidate_count": payload.get("candidate_count", 0),
        "status": payload.get("status", "unknown"),
        "provider": payload.get("provider", "alpaca"),
        "feed": payload.get("historical_feed", "iex"),
        "limitations": payload.get("limitations", []),
        "research_only": True, "trading_enabled": False,
    }


FORM_EXPLANATIONS = {
    "8-K": "Material corporate event disclosure; review the document for the actual event.",
    "10-Q": "Quarterly financial report; compare financials and risk disclosures.",
    "10-K": "Annual financial report; review business, financials and risks.",
    "4": "Insider ownership transaction report; transaction direction and intent require document review.",
    "13D": "Beneficial ownership disclosure; not proof of an acquisition.",
    "13G": "Beneficial ownership disclosure; not proof of an acquisition.",
    "SC 13D": "Beneficial ownership disclosure; not proof of an acquisition.",
    "SC 13G": "Beneficial ownership disclosure; not proof of an acquisition.",
}


def filing_brief(result):
    """Describe verified SEC filing metadata without inventing the filing's contents."""
    rows = result.get("filings", [])[:5]
    insider_rows = [row for row in result.get("filings", []) if row.get("form") in ("4", "4/A")][:3]
    return {
        "company": result.get("company"),
        "source": "SEC EDGAR",
        "filings": [{
            "form": row["form"], "filed_at": row["filed_at"],
            "document_url": row["document_url"],
            "meaning": FORM_EXPLANATIONS.get(row["form"], "Public disclosure; read source document."),
        } for row in rows],
        "ownership_filings": [{"form": row["form"], "filed_at": row["filed_at"], "document_url": row["document_url"]} for row in insider_rows],
        "filing_count_in_90_days": result.get("count", 0),
        "summary": ("Recent public SEC filings found; their contents have not been analyzed."
                    if rows else "No matching SEC filings in the past 90 days."),
        "interpretation": "filing_type_only_not_catalyst_confirmation",
    }


async def enrich_candidates(payload, *, lookup=lookup_filings, max_lookups=5):
    """Bound SEC requests, and never turn an SEC outage into a failed stock scan."""
    candidates = payload.get("candidates", [])
    for item in candidates[:max_lookups]:
        try:
            result = await lookup(ticker=item["symbol"])
            item["sec_research"] = filing_brief(result)
            item["insider_intelligence"] = summarize_insider_filings({"filings": item["sec_research"].get("ownership_filings", []), "status": item["sec_research"].get("status")})
        except Exception:
            log.warning("SEC metadata unavailable for %s", item.get("symbol"))
            item["sec_research"] = {"status": "unavailable", "filings": [],
                                     "summary": "SEC research temporarily unavailable."}
            item["insider_intelligence"] = summarize_insider_filings(item["sec_research"])
    return payload


@router.post("/stocks/run")
async def run_stock_scan():
    try:
        result = await discover_liquidity(limit=12, offset=0, include_no_setup=False)
        payload = await enrich_with_ai(await enrich_insider_transactions(await enrich_candidates(summarize(result))))
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""INSERT INTO public.sentinel_stock_scans (payload)
                    VALUES (%s::jsonb) RETURNING id""",
                    (__import__("json").dumps(payload),))
                run_id = cur.fetchone()["id"]
        return {"run_id": run_id, "analyzed_count": payload["analyzed_count"],
                "candidate_count": payload["candidate_count"],
                "trading_enabled": False}
    except Exception:
        log.exception("Background stock discovery failed")
        raise HTTPException(503, "Stock discovery scan unavailable")


@router.get("/stocks/latest")
def latest_stock_scan():
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT id, recorded_at, payload
                    FROM public.sentinel_stock_scans
                    ORDER BY recorded_at DESC, id DESC LIMIT 1""")
                row = cur.fetchone()
        if not row:
            return {"status": "no_scans", "candidates": [],
                    "research_only": True, "trading_enabled": False}
        age = (datetime.now(timezone.utc) - row["recorded_at"]).total_seconds()
        return {"run_id": row["id"], "recorded_at": row["recorded_at"].isoformat(),
                "stale": age > 6 * 3600, **row["payload"]}
    except Exception:
        log.exception("Stored stock scan unavailable")
        raise HTTPException(503, "Stored stock scan unavailable")
