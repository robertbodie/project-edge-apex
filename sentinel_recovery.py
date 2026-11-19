"""Authenticated, rate-bounded Sentinel stale-scan recovery.

GitHub Actions schedules are best-effort. When an authorized user opens Apex
and both background sources have become stale, this route may queue *only*
the existing research-only stock and Coinbase scan functions.

PostgreSQL atomically reserves a per-source 15-minute cooldown before a scan is
started. This avoids duplicate UI polling requests across app workers.
A queued attempt is not proof of saved data. No broker order APIs are imported.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, HTTPException

from sentinel_history import connection, run as crypto_scan
from sentinel_stocks import run_stock_scan

router = APIRouter(prefix="/api/sentinel", tags=["sentinel"])
log = logging.getLogger("edge-apex.sentinel.recovery")

# Aligned to the /api/apex/brief freshness rules.
AGE_LIMITS = {"stock": timedelta(minutes=45), "crypto": timedelta(hours=3)}
RETRY_MINUTES = 15
ALLOWED_STATUSES = {"QUEUED", "SUCCEEDED", "FAILED", "SKIPPED_FRESH"}


def initialize():
    """Create an opt-in recovery ledger without changing historical scan tables."""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS public.sentinel_recovery_leases (
                kind TEXT PRIMARY KEY CHECK (kind IN ('stock','crypto')),
                reserved_at TIMESTAMPTZ NOT NULL,
                retry_after TIMESTAMPTZ NOT NULL,
                finished_at TIMESTAMPTZ,
                state TEXT NOT NULL CHECK (state IN
                    ('QUEUED','SUCCEEDED','FAILED','SKIPPED_FRESH'))
            )""")


def needs_recovery(last_stored, kind, *, now=None):
    """Conservatively classify missing, future, naive, and stale timestamps."""
    if kind not in AGE_LIMITS:
        raise ValueError("Unsupported research source")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("Expected aware timestamp")
    if not isinstance(last_stored, datetime) or last_stored.tzinfo is None:
        return True
    age = now - last_stored.astimezone(timezone.utc)
    return age > AGE_LIMITS[kind] or age < -timedelta(minutes=5)


def last_saved_timestamps(cur):
    """Read authoritative PostgreSQL timestamps, not page/browser clocks."""
    cur.execute("""SELECT recorded_at FROM public.sentinel_stock_scans
                ORDER BY recorded_at DESC,id DESC LIMIT 1""")
    a = cur.fetchone()
    cur.execute("""SELECT retrieved_at FROM public.sentinel_snapshots
                ORDER BY retrieved_at DESC,id DESC LIMIT 1""")
    b = cur.fetchone()
    return {
        "stock": a.get("recorded_at") if isinstance(a, dict) else None,
        "crypto": b.get("retrieved_at") if isinstance(b, dict) else None,
    }


def reserve_recovery(cur, kind):
    if kind not in AGE_LIMITS:
        raise ValueError("Invalid recovery reservation")
    cur.execute("""INSERT INTO public.sentinel_recovery_leases AS existing
                (kind,reserved_at,retry_after,finished_at,state)
                VALUES (%s,NOW(),NOW()+INTERVAL '15 minutes',NULL,'QUEUED')
                ON CONFLICT (kind) DO UPDATE
                SET reserved_at=EXCLUDED.reserved_at,
                    retry_after=EXCLUDED.retry_after,
                    finished_at=NULL,
                    state='QUEUED'
                WHERE existing.retry_after <= NOW()
                  AND (existing.state <> 'QUEUED'
                       OR existing.reserved_at <= NOW() - INTERVAL '30 minutes')
                RETURNING reserved_at""", (kind,))
    result = cur.fetchone()
    stamp = result.get("reserved_at") if isinstance(result, dict) else None
    return stamp if isinstance(stamp, datetime) and stamp.tzinfo else None


def record_recovery_result(kind, state, reservation):
    if (kind not in AGE_LIMITS or state not in ALLOWED_STATUSES - {"QUEUED"}
            or not isinstance(reservation, datetime) or reservation.tzinfo is None):
        raise ValueError("Invalid recovery outcome")
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""UPDATE public.sentinel_recovery_leases
                SET finished_at=NOW(),state=%s
                WHERE kind=%s AND reserved_at=%s AND state='QUEUED'""",
                (state, kind, reservation))


async def _run_one(kind, reservation):
    """Use existing bounded, read-only scans only after source recheck."""
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                latest = last_saved_timestamps(cur)[kind]
        if not needs_recovery(latest, kind):
            record_recovery_result(kind, "SKIPPED_FRESH", reservation)
            return
        result = await (run_stock_scan() if kind == "stock" else crypto_scan())
        if (not isinstance(result, dict) or type(result.get("run_id")) is not int
                or result.get("trading_enabled") is not False):
            raise RuntimeError("Research scan did not confirm safe persistence")
        record_recovery_result(kind, "SUCCEEDED", reservation)
        log.info("Authorized stale %s research recovery stored", kind)
    except Exception as exc:
        # No provider payload, account ID, credentials, or response body in logs.
        log.warning("Stale %s research recovery failed (%s)", kind, type(exc).__name__)
        try:
            record_recovery_result(kind, "FAILED", reservation)
        except Exception:
            log.error("Unable to record stale research recovery outcome")


async def recover_research_background(reservations):
    """The post-response worker is best-effort and has no broker execution."""
    await asyncio.gather(*(_run_one(kind, stamp) for kind, stamp in reservations))


@router.post("/recovery")
async def request_stale_recovery(background_tasks: BackgroundTasks):
    """Read source freshness and queue at most one recovery per source/15m.

    This route is protected by the same EDGE token as every Sentinel route.
    Returning QUEUED never asserts that the scan has completed successfully.
    """
    try:
        now = datetime.now(timezone.utc)
        queued = []
        reservations = []
        statuses = {}
        with connection() as conn:
            with conn.cursor() as cur:
                timestamps = last_saved_timestamps(cur)
                for kind in ("stock", "crypto"):
                    if not needs_recovery(timestamps[kind], kind, now=now):
                        statuses[kind] = "fresh"
                    else:
                        reservation = reserve_recovery(cur, kind)
                        if reservation is not None:
                            queued.append(kind)
                            reservations.append((kind, reservation))
                            statuses[kind] = "queued"
                        else:
                            statuses[kind] = "cooldown_or_in_progress"
        if queued:
            background_tasks.add_task(
                recover_research_background, tuple(reservations))
        return {
            "research_only": True, "trading_enabled": False,
            "broker_orders_submitted": 0, "queued": queued,
            "sources": statuses,
            "cooldown_minutes": RETRY_MINUTES,
            "note": ("Queued recovery is best-effort, not proof of a successful "
                     "scan or current prices. GitHub schedules remain independent."),
        }
    except Exception as exc:
        log.warning("Stale research recovery unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "Automatic research recovery is unavailable") from exc


@router.get("/recovery/status")
def stale_recovery_status():
    """Bounded read-only diagnostics; never exposes credentials or raw errors."""
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                timestamps = last_saved_timestamps(cur)
                cur.execute("""SELECT kind,reserved_at,finished_at,retry_after,state
                    FROM public.sentinel_recovery_leases LIMIT 2""")
                rows = cur.fetchall()
        latest = {x["kind"]: x for x in rows if isinstance(x, dict)
                  and x.get("kind") in AGE_LIMITS}
        return {
            "research_only": True, "trading_enabled": False,
            "sources": {
                kind: {
                    "fresh": not needs_recovery(timestamps[kind], kind),
                    "last_saved_at": (
                        timestamps[kind].isoformat()
                        if isinstance(timestamps[kind], datetime) else None),
                    "last_recovery_attempt_at": (
                        latest[kind]["reserved_at"].isoformat()
                        if kind in latest and latest[kind]["reserved_at"] else None),
                    "last_recovery_outcome": (
                        latest[kind].get("state") if kind in latest else "NEVER_ATTEMPTED"),
                    "attempt_finished_at": (
                        latest[kind]["finished_at"].isoformat()
                        if kind in latest and latest[kind]["finished_at"] else None),
                } for kind in ("stock", "crypto")
            },
            "retry_policy": "one_attempt_per_source_per_15_minutes",
            "execution_authorized": False,
        }
    except Exception as exc:
        log.warning("Research recovery diagnostics unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "Recovery diagnostics unavailable") from exc
