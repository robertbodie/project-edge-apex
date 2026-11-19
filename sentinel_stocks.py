"""Scheduled, persisted, read-only stock candidate discovery."""
import logging
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Query
from sentinel_history import connection
from liquidity_first_discovery import discover_liquidity
from sentinel_broad_discovery import broad_priority_discovery
from apex_decision_engine import evaluate_stock_scan
from sentinel_filings import filings as lookup_filings
from sentinel_ai_briefs import enrich_with_ai
from sentinel_insiders import summarize_insider_filings
from sentinel_form4_fetch import enrich_insider_transactions
from sentinel_evidence_enrichment import enrich_stock_news, enrich_fundamentals
from sentinel_stock_rotation import (
    create_rotation_table, reserve_scan_cycle, coverage_report,
)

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
            create_rotation_table(cur)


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
            "prefilter_priority": x.get("prefilter_priority"),
            "resistance_20": x.get("resistance_20"),
            "support_20": x.get("support_20"),
        })
    return {
        "candidates": items,
        "analyzed_count": payload.get("analyzed_count", 0),
        "candidate_count": payload.get("candidate_count", 0),
        "status": payload.get("status", "unknown"),
        "provider": payload.get("provider", "alpaca"),
        "feed": payload.get("historical_feed", "iex"),
        "limitations": payload.get("limitations", []),
        "discovery_mode": payload.get("version", "legacy"),
        "prefilter_top": payload.get("prefilter_top", []),
        # Scan evidence: directory pages touched are not symbols technically
        # analyzed. The raw symbol list records only valid historical bars.
        "coverage": {
            "rotation_cycle": payload.get("rotation_cycle"),
            "rotation_start_offset": payload.get("rotation_start_offset"),
            "rotation_row_shift": payload.get("rotation_row_shift"),
            "sampled_page_offsets": payload.get("sampled_page_offsets", []),
            "directory_pages_total": payload.get("directory_pages_total"),
            "eligible_universe_count": payload.get("total_eligible"),
            "directory_records_examined": payload.get("directory_records_examined"),
            "snapshot_symbols_requested": payload.get("snapshot_symbols_requested"),
            "snapshot_symbols_received": payload.get("snapshot_symbols_received"),
            "snapshot_symbols_observed": payload.get("snapshot_symbols_observed", []),
            "snapshot_valid_prefilter_count": payload.get("snapshot_valid_prefilter_count"),
            "snapshot_batch_failures": payload.get("snapshot_batch_failures"),
            "snapshot_batches_attempted": payload.get("snapshot_batches_attempted"),
            "rotation_group_count": payload.get("rotation_group_count"),
            "snapshot_symbols_passing_prefilter": payload.get("snapshot_symbols_passing_prefilter"),
            "history_requests_attempted": payload.get("history_requests_attempted"),
            "analyzed_count": payload.get("analyzed_count"),
            "analyzed_symbols": payload.get("analyzed_symbols", []),
            "provider_failures": payload.get("failure_count"),
            "history_request_budget": payload.get("history_request_budget"),
            "prefilter_method": "capped_daily_iex_movement_relative_volume_and_dollar_volume_heuristic"
                if payload.get("version") == "1.6.0" else "legacy",
        },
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
        # An atomic reservation advances even after upstream failure.
        # Bulk directory discovery precedes a rotating 400-symbol snapshot
        # window; 24 history calls and 12 full analyses remain hard limits.
        cycle = reserve_scan_cycle(connection)
        result = await broad_priority_discovery(cycle_index=cycle)
        payload = await enrich_candidates(summarize(result))
        payload = await enrich_insider_transactions(payload)
        payload = await enrich_fundamentals(payload)
        payload = await enrich_stock_news(payload)
        payload = await enrich_with_ai(payload)
        # Freeze the research verdict inside the scan payload in the same
        # durable insert. Historical decisions are never silently recomputed.
        payload = evaluate_stock_scan(payload)
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""INSERT INTO public.sentinel_stock_scans (payload)
                    VALUES (%s::jsonb) RETURNING id""",
                    (__import__("json").dumps(payload),))
                run_id = cur.fetchone()["id"]
        return {"run_id": run_id, "analyzed_count": payload["analyzed_count"],
                "candidate_count": payload["candidate_count"],
                "rotation_cycle": cycle,
                "rotation_start_offset": payload["coverage"]["rotation_start_offset"],
                "directory_pages_total": payload["coverage"]["directory_pages_total"],
                "history_requests_attempted": payload["coverage"]["history_requests_attempted"],
                "snapshot_symbols_requested": payload["coverage"]["snapshot_symbols_requested"],
                "snapshot_symbols_received": payload["coverage"]["snapshot_symbols_received"],
                "snapshot_valid_prefilter_count": payload["coverage"]["snapshot_valid_prefilter_count"],
                "discovery_mode": payload["discovery_mode"],
                "apex_decision_counts": payload["apex_decision_engine"]["counts"],
                "trading_enabled": False}
    except Exception:
        log.exception("Background stock discovery failed")
        raise HTTPException(503, "Stock discovery scan unavailable")


@router.get("/stocks/coverage")
def stock_coverage_24h():
    """Read actual stored 24h coverage without launching a market scan."""
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT recorded_at,payload
                    FROM public.sentinel_stock_scans
                    WHERE recorded_at >= NOW() - INTERVAL '24 hours'
                    ORDER BY recorded_at DESC,id DESC LIMIT 120""")
                rows = cur.fetchall()
        return coverage_report(rows)
    except Exception as exc:
        log.warning("Stock discovery coverage unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "Stock scan coverage unavailable") from exc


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
                "stale": age > 45 * 60, **row["payload"]}
    except Exception:
        log.exception("Stored stock scan unavailable")
        raise HTTPException(503, "Stored stock scan unavailable")

def scan_diagnostics(payload):
    """Summarize persisted scan evidence without exposing credentials or raw filing bodies."""
    candidates = payload.get("candidates", []) if isinstance(payload, dict) else []
    if not isinstance(candidates, list):
        candidates = []
    sec_checked = sum(isinstance(c, dict) and isinstance(c.get("sec_research"), dict)
                      and c["sec_research"].get("status") != "unavailable"
                      for c in candidates)
    ai_generated = sum(isinstance(c, dict) and isinstance(c.get("research_brief"), dict)
                       and c["research_brief"].get("status") == "ai_generated_unverified_interpretation"
                       for c in candidates)
    documents = sum(int(c.get("insider_intelligence", {}).get("documents_checked", 0) or 0)
                    for c in candidates if isinstance(c, dict) and isinstance(c.get("insider_intelligence"), dict))
    failed = sum(int(c.get("insider_intelligence", {}).get("documents_unavailable", 0) or 0)
                 for c in candidates if isinstance(c, dict) and isinstance(c.get("insider_intelligence"), dict))
    verified = sum(len(c.get("insider_intelligence", {}).get("verified_transactions", []))
                   for c in candidates if isinstance(c, dict) and isinstance(c.get("insider_intelligence"), dict)
                   and isinstance(c["insider_intelligence"].get("verified_transactions"), list))
    ai_http_statuses = {}
    ai_failures = {}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        brief = candidate.get("research_brief")
        if not isinstance(brief, dict):
            continue
        code = brief.get("provider_http_status")
        if type(code) is int and 400 <= code <= 599:
            label = str(code)
            ai_http_statuses[label] = ai_http_statuses.get(label, 0) + 1
        reason = brief.get("failure_reason")
        if isinstance(reason, str) and reason in (
            "groq_key_not_configured", "groq_authentication_failed",
            "groq_rate_limit_or_quota", "groq_provider_http_error",
            "groq_response_invalid", "groq_network_or_timeout",
            "groq_bad_request", "groq_model_or_endpoint_not_found",
            "groq_provider_unavailable"):
            ai_failures[reason] = ai_failures.get(reason, 0) + 1
    fundamentals_checked = sum(isinstance(c, dict) and isinstance(c.get("fundamental_evidence"), dict)
        and c["fundamental_evidence"].get("status") in ("reported", "reported_with_warnings") for c in candidates)
    news_checked = sum(isinstance(c, dict) and isinstance(c.get("news_evidence"), dict)
        and c["news_evidence"].get("status") in ("headlines_found", "no_recent_headlines") for c in candidates)
    news_headlines = sum(len(c.get("news_evidence", {}).get("headlines", []))
        for c in candidates if isinstance(c, dict) and isinstance(c.get("news_evidence"), dict))
    return {"fundamentals_checked":fundamentals_checked, "news_checked":news_checked,
            "news_headlines":news_headlines,
            "candidates":len(candidates),"sec_candidates_checked":sec_checked,
            "ai_briefs_generated":ai_generated,"ai_fallback_reasons":ai_failures,"ai_http_statuses":ai_http_statuses,"form4_documents_checked":documents,
            "form4_documents_unavailable":failed,"verified_insider_transactions":verified,
            "research_only":True,"trading_enabled":False}

@router.get("/stocks/diagnostics")
def stock_scan_diagnostics():
    """Report the last persisted scan's actual enrichment coverage, not a live health claim."""
    latest = latest_stock_scan()
    if latest.get("status") == "no_scans":
        return {"status":"no_scans","diagnostics":scan_diagnostics(latest)}
    return {"status":"stale" if latest["stale"] else "saved_scan",
            "run_id":latest["run_id"],"recorded_at":latest["recorded_at"],
            "diagnostics":scan_diagnostics(latest)}
