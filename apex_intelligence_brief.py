"""Unified read-only Apex briefing built from already-persisted Sentinel research.

No generated market data, trade plans or autonomous execution decisions.
The 15-minute Sentinel jobs own collection and Groq enrichment; this endpoint
only reports the most recent stored evidence with explicit freshness.
"""
from datetime import datetime, timezone
import logging

from fastapi import APIRouter, HTTPException
from sentinel_history import connection
from sentinel_stock_rotation import coverage_report
from apex_decision_engine import VERSION as DECISION_VERSION, crypto_research_decisions

router = APIRouter(prefix="/api/apex", tags=["apex-intelligence"])
log = logging.getLogger("edge-apex.brief")


def _age_seconds(stamp, now):
    if not isinstance(stamp, datetime) or stamp.tzinfo is None:
        return None
    return max(0, int((now - stamp).total_seconds()))


def _safe_text(value, max_length=400):
    return value[:max_length] if isinstance(value, str) else None


def _stock_record(row, now):
    if not row:
        return {"status": "no_scans", "recorded_at": None, "analyzed_count": 0,
                "candidate_count": 0, "candidates": []}
    payload = row.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("Invalid stored stock scan")
    age = _age_seconds(row.get("recorded_at"), now)
    if age is None:
        raise ValueError("Stock scan lacks timestamp")
    stale = age > 45 * 60  # 3 expected 15-minute scan intervals
    candidates = []
    for item in (payload.get("candidates") or [])[:10]:
        if not isinstance(item, dict) or not isinstance(item.get("symbol"), str):
            continue
        brief = item.get("research_brief")
        brief = brief if isinstance(brief, dict) else {}
        # This is a saved research candidate, not necessarily an execution signal.
        fundamental = item.get("fundamental_evidence")
        fundamental = fundamental if isinstance(fundamental, dict) else {}
        news = item.get("news_evidence")
        news = news if isinstance(news, dict) else {}
        insider = item.get("insider_intelligence")
        insider = insider if isinstance(insider, dict) else {}
        headlines = news.get("headlines") or []
        if not isinstance(headlines, list):
            headlines = []
        transactions = insider.get("verified_transactions") or []
        if not isinstance(transactions, list):
            transactions = []
        priority = item.get("prefilter_priority")
        priority = priority if isinstance(priority, dict) else {}
        score = priority.get("priority_points")
        candidates.append({
            "prefilter_priority_points": score
                if type(score) in (int,float) and 0 <= score <= 150 else None,
            "prefilter_note": "Capped IEX snapshot heuristic, not forecast",
            "fundamentals_status": _safe_text(fundamental.get("status"), 40) or "not_checked",
            "news_status": _safe_text(news.get("status"), 40) or "not_checked",
            "news_headline_count": len(headlines),
            "recent_headlines": [
                {"headline": _safe_text(article.get("headline"), 190),
                 "published_at": _safe_text(article.get("published_at"), 50),
                 "publisher": _safe_text(article.get("source"), 80)}
                for article in headlines[:3] if isinstance(article, dict)
            ],
            "public_insider_status": _safe_text(insider.get("status"), 40) or "not_checked",
            "public_insider_transactions_count": len(transactions),
            "source_policy": "Research sources are inputs to an independent experimental paper risk gate; this saved scan is not an order approval.",
            "symbol": _safe_text(item["symbol"], 16),
            "stage": _safe_text(item.get("stage"), 48),
            "as_of": _safe_text(item.get("as_of"), 50),
            "conditions_met": item.get("conditions_met") if type(item.get("conditions_met")) is int else None,
            "conditions_total": item.get("conditions_total") if type(item.get("conditions_total")) is int else None,
            "research_summary": _safe_text(brief.get("summary"), 400),
            "research_provenance": "GROQ_UNVERIFIED" if brief.get("status") == "ai_generated_unverified_interpretation" else "DETERMINISTIC_OR_UNAVAILABLE",
            "execution_confirmed": False,
        })
    persisted = payload.get("apex_decision_engine")
    if not isinstance(persisted,dict) or persisted.get("version")!=DECISION_VERSION:
        persisted = None
    return {
        "decision_engine": ({
            "status":"stored_stale" if stale else "stored",
            "version":DECISION_VERSION,
            "evaluated_at":persisted.get("evaluated_at"),
            "counts":persisted.get("counts", {}),
            "decisions":(persisted.get("decisions") or [])[:12],
            "execution_authorized":False,
            "trading_enabled":False,
        } if persisted else {
            "status":"not_yet_recorded",
            "counts":{"PAPER_TEST_CANDIDATE":0,"WATCH":0,"REJECT":0},
            "decisions":[],
            "execution_authorized":False,
            "trading_enabled":False,
        }),
        "status": "stale" if stale else "saved_scan",
        "recorded_at": row["recorded_at"].isoformat(),
        "age_seconds": age,
        "analyzed_count": payload.get("analyzed_count", 0),
        "candidate_count": payload.get("candidate_count", 0),
        "candidates": candidates,
        "scope": "rolling_broad_priority_screen"
            if payload.get("discovery_mode") == "1.6.0"
            else "sampled_liquidity_discovery",
        "discovery_mode": payload.get("discovery_mode","legacy"),
        "funnel": {
            "snapshots_requested": (payload.get("coverage") or {}).get("snapshot_symbols_requested"),
            "snapshots_received": (payload.get("coverage") or {}).get("snapshot_symbols_received"),
            "snapshots_eligible": (payload.get("coverage") or {}).get("snapshot_valid_prefilter_count"),
            "history_requests": (payload.get("coverage") or {}).get("history_requests_attempted"),
            "historical_analyses": payload.get("analyzed_count",0),
            "deep_enriched_candidates": len(candidates),
        },
    }


def _crypto_record(row, now):
    if not row:
        return {"status": "no_scans", "retrieved_at": None, "analyzed_count": 0, "assets": []}
    payload = row.get("payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("assets"), list):
        raise ValueError("Invalid stored crypto scan")
    age = _age_seconds(row.get("retrieved_at"), now)
    if age is None:
        raise ValueError("Crypto scan lacks timestamp")
    assets = []
    for item in payload["assets"][:10]:
        if not isinstance(item, dict) or not isinstance(item.get("pair"), str):
            continue
        assets.append({
            "pair": _safe_text(item["pair"], 24),
            "status": _safe_text(item.get("status"), 30),
            "classification": _safe_text(item.get("classification"), 40),
            "conditions_met": item.get("conditions_met") if type(item.get("conditions_met")) is int else None,
            "conditions_total": item.get("conditions_total") if type(item.get("conditions_total")) is int else None,
        })
    return {
        "research_decisions": crypto_research_decisions(
            payload["assets"], scan_at=row["retrieved_at"].isoformat(), now=now),
        "decision_scope":"watch_or_reject_only_no_crypto_paper_authorization",
        "status": "stale" if age > 3 * 3600 else "saved_scan",
        "retrieved_at": row["retrieved_at"].isoformat(),
        "age_seconds": age,
        "analyzed_count": payload.get("analyzed_count", 0),
        "assets": assets,
        "scope": "public_coinbase_exchange_hourly_candles_not_portfolio",
    }


def build_persisted_brief(stock_row=None, crypto_row=None, *, now=None,
                          stock_coverage=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone aware")
    stock = _stock_record(stock_row, now)
    if stock_coverage is not None:
        stock["rolling_coverage_24h"] = stock_coverage
    crypto = _crypto_record(crypto_row, now)
    fresh_stock = stock["status"] == "saved_scan"
    fresh_crypto = crypto["status"] == "saved_scan"
    if fresh_stock:
        count = stock.get("candidate_count", 0)
        market_summary = (
            f"The last saved stock discovery fully analyzed {stock['analyzed_count']} sampled symbols "
            f"and flagged {count} research candidate(s). "
            "These are not confirmed breakout execution signals or approved orders."
        )
    elif stock["status"] == "stale":
        market_summary = "The saved stock discovery is stale. Do not treat its candidates as current signals."
    else:
        market_summary = "No saved stock discovery is available yet."
    if not fresh_crypto:
        market_summary += " Crypto research is stale or unavailable."
    if not fresh_stock or stock.get("decision_engine",{}).get("status") != "stored":
        market_summary += " Apex decision memory is missing or stale until a new saved research scan runs."
    else:
        decision_counts = stock["decision_engine"].get("counts", {})
        market_summary += (
            f" Apex research decisions: {decision_counts.get('PAPER_TEST_CANDIDATE',0)} "
            f"paper-test candidate(s), {decision_counts.get('WATCH',0)} watch, "
            f"{decision_counts.get('REJECT',0)} rejected; no execution authorized."
        )
    return {
        "mode": "PERSISTED_RESEARCH",
        "research_only": True,
        "trading_instruction": False,
        "generated_at": now.isoformat(),
        "status": "fresh" if fresh_stock and fresh_crypto else "partial" if fresh_stock or fresh_crypto else "stale_or_missing",
        "summary": market_summary,
        "stock": stock,
        "crypto": crypto,
        "plan": [
            {"step": "Discover", "state": "evidence_only", "detail": "Persisted Sentinel research"},
            {"step": "Confirm", "state": "not_assessed", "detail": "Execution breakout scanner is separate"},
            {"step": "Risk", "state": "not_assessed", "detail": "Broker risk checks occur at execution"},
            {"step": "Execute", "state": "not_assessed", "detail": "No orders are initiated by this briefing"},
        ],
        "note": "Stock research may include unverified Groq summaries from stored metadata. This briefing is not a live scan, broker order, real-time alert, or promise of continuous updates.",
    }


@router.get("/brief")
def get_persisted_brief():
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT recorded_at, payload FROM public.sentinel_stock_scans
                               ORDER BY recorded_at DESC, id DESC LIMIT 1""")
                stock_row = cur.fetchone()
                cur.execute("""SELECT retrieved_at, payload FROM public.sentinel_snapshots
                               ORDER BY retrieved_at DESC, id DESC LIMIT 1""")
                crypto_row = cur.fetchone()
                cur.execute("""SELECT recorded_at,payload
                    FROM public.sentinel_stock_scans
                    WHERE recorded_at >= NOW() - INTERVAL '24 hours'
                    ORDER BY recorded_at DESC,id DESC LIMIT 120""")
                stock_rows = cur.fetchall()
        now = datetime.now(timezone.utc)
        return build_persisted_brief(
            stock_row, crypto_row, now=now,
            stock_coverage=coverage_report(stock_rows, now=now))
    except Exception as exc:
        log.error("Persisted Apex briefing unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "Saved Apex intelligence is unavailable") from exc


@router.get("/decision-history")
def get_persisted_decision_history():
    """Read research verdicts as originally recorded; never recompute old scans."""
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT recorded_at,payload FROM public.sentinel_stock_scans
                    ORDER BY recorded_at DESC,id DESC LIMIT 16""")
                rows=cur.fetchall()
        snapshots=[]
        for row in rows:
            raw=row.get("payload")
            if not isinstance(raw,dict):
                continue
            item=raw.get("apex_decision_engine")
            if not isinstance(item,dict) or item.get("version")!=DECISION_VERSION:
                continue
            decisions=item.get("decisions")
            if not isinstance(decisions,list):
                continue
            snapshots.append({
                "scan_recorded_at":row["recorded_at"].isoformat(),
                "engine_evaluated_at":item.get("evaluated_at"),
                "counts":item.get("counts",{}),
                "decisions":[{
                    "symbol":d.get("symbol"),"label":d.get("label"),
                    "priority_points":d.get("priority_points"),
                    "reasons":d.get("reasons",[])[:5],
                    "contradictions":d.get("contradictions",[])[:4],
                    "data_gaps":d.get("data_gaps",[])[:4],
                } for d in decisions[:8] if isinstance(d,dict)],
            })
            if len(snapshots)>=12:
                break
        return {"mode":"PERSISTED_RESEARCH_DECISIONS",
                "version":DECISION_VERSION,
                "recent_snapshots":snapshots,
                "snapshots_with_decisions":len(snapshots),
                "history_scope":"last_16_stock_scans_max_12_decision_records",
                "retroactive_backfill":False,
                "execution_authorized":False,
                "trading_enabled":False}
    except Exception as exc:
        log.warning("Apex decision history unavailable: %s",type(exc).__name__)
        raise HTTPException(503,"Saved research decision history unavailable") from exc
