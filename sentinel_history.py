"""Sentinel scan history: authenticated, read-only research collection and comparison.

A scheduler can later call POST /api/sentinel/run with the EDGE token.
This module does not start a background job or deliver notifications.
"""
import os
import logging
import psycopg
from psycopg.rows import dict_row
from fastapi import APIRouter, HTTPException, Query
from crypto_research import scan
from sentinel_changes import compare_scans

router = APIRouter(prefix="/api/sentinel", tags=["sentinel"])
log = logging.getLogger("edge-apex.sentinel")


def connection():
    url = os.getenv("DATABASE_URL", "").strip()
    if not url or not url.startswith(("postgresql://", "postgres://")):
        raise RuntimeError("PostgreSQL database not configured")
    return psycopg.connect(url, sslmode="require", connect_timeout=10,
                           row_factory=dict_row)


def initialize():
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS public.sentinel_snapshots (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                retrieved_at TIMESTAMPTZ NOT NULL,
                payload JSONB NOT NULL,
                recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )""")
            cur.execute("""CREATE INDEX IF NOT EXISTS sentinel_snapshots_recent
                           ON public.sentinel_snapshots (retrieved_at DESC, id DESC)""")


def validate_snapshot(snapshot):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("assets"), list):
        raise ValueError("Invalid scan result")
    if snapshot.get("source") != "public_hourly_candles_not_portfolio":
        raise ValueError("Unexpected research source")
    return snapshot


@router.get("/history")
def history(limit: int = Query(12, ge=1, le=48)):
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT id, retrieved_at, payload
                    FROM public.sentinel_snapshots
                    ORDER BY retrieved_at DESC, id DESC LIMIT %s""", (limit,))
                rows = cur.fetchall()
        return {"snapshots": [{"id": row["id"],
                 "retrieved_at": row["retrieved_at"].isoformat(),
                 "analyzed_count": row["payload"].get("analyzed_count"),
                 "requested_count": row["payload"].get("requested_count")}
                 for row in rows], "count": len(rows), "trading_enabled": False}
    except Exception:
        log.exception("Sentinel history unavailable")
        raise HTTPException(503, "Sentinel history unavailable")


def build_feed(rows, *, now=None):
    """Build evidence-backed research changes from stored snapshots."""
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    if not rows:
        return {"status": "no_scans", "items": [], "scan_count": 0,
                "research_only": True, "trading_enabled": False}
    latest = rows[0]
    latest_time = latest["retrieved_at"]
    if (now - latest_time).total_seconds() > 3 * 3600:
        return {"status": "stale", "items": [], "scan_count": len(rows),
                "last_scan_at": latest_time.isoformat(),
                "research_only": True, "trading_enabled": False}
    items = []
    # Pairwise chronological comparisons; newest changes appear first.
    for current, previous in zip(rows, rows[1:]):
        try:
            result = compare_scans(previous["payload"], current["payload"],
                                   now=current["retrieved_at"])
        except (ValueError, TypeError, KeyError):
            continue
        for change in result["changes"]:
            items.append({
                **change, "observed_at": current["retrieved_at"].isoformat(),
                "scan_id": current["id"],
                "source": "Coinbase Exchange public hourly candles",
                "evidence_type": "technical_conditions",
                "not_a_recommendation": True,
            })
    return {"status": "ready" if len(rows) > 1 else "awaiting_second_scan",
            "items": items[:50], "scan_count": len(rows),
            "last_scan_at": latest_time.isoformat(),
            "research_only": True, "trading_enabled": False}


@router.get("/feed")
def feed(limit: int = Query(12, ge=2, le=48)):
    """Recent meaningful technical changes; no fabricated news or predictions."""
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""SELECT id, retrieved_at, payload
                    FROM public.sentinel_snapshots
                    ORDER BY retrieved_at DESC, id DESC LIMIT %s""", (limit,))
                rows = cur.fetchall()
        return build_feed(rows)
    except Exception:
        log.exception("Sentinel feed unavailable")
        raise HTTPException(503, "Sentinel feed unavailable")


@router.post("/run")
async def run():
    """On-demand scan now; intended as the entry point for a future scheduler."""
    try:
        current = validate_snapshot(await scan())
        with connection() as conn:
            with conn.cursor() as cur:
                # Serialize concurrent scans and avoid duplicate hourly snapshots.
                cur.execute("SELECT pg_advisory_xact_lock(821104)")
                cur.execute("""SELECT retrieved_at, payload FROM public.sentinel_snapshots
                    ORDER BY retrieved_at DESC, id DESC LIMIT 1""")
                previous = cur.fetchone()
                cur.execute("""INSERT INTO public.sentinel_snapshots (retrieved_at, payload)
                    VALUES (%s, %s::jsonb) RETURNING id""",
                    (current["retrieved_at"], __import__("json").dumps(current)))
                run_id = cur.fetchone()["id"]
        changes = None
        if previous:
            try:
                changes = compare_scans(previous["payload"], current)
            except ValueError:
                log.info("Prior Sentinel snapshot cannot be compared")
        return {"run_id": run_id, "retrieved_at": current["retrieved_at"],
                "analyzed_count": current["analyzed_count"],
                "comparison": changes, "trading_enabled": False,
                "scheduled": False, "notifications_sent": False}
    except HTTPException:
        raise
    except Exception:
        log.exception("Sentinel scan could not be stored")
        raise HTTPException(503, "Sentinel scan or persistence unavailable")
