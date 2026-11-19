"""Atomic rolling-stock scan cursor and honest sampled-market coverage metrics.

A reserved cursor identifies an *attempt*, not proof a provider scanned
anything. Scan failures may leave gaps; later cycles revisit every page.
Coverage statistics distinguish examined directory pages, requested snapshots,
and genuinely analyzed daily-history symbols. Read-only; no broker execution.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

SYMBOL = re.compile(r"^[A-Z0-9]{1,8}(?:[.-][A-Z0-9]{1,3})?$")
PAGE_SIZE = 100
MAX_ROWS = 120
MAX_REPORT_AGE = timedelta(minutes=45)
HISTORY_WINDOW = timedelta(hours=24)


def create_rotation_table(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS public.sentinel_stock_cursor (
        id SMALLINT PRIMARY KEY CHECK (id=1),
        next_cycle BIGINT NOT NULL DEFAULT 0 CHECK (next_cycle >= 0),
        last_reserved_at TIMESTAMPTZ
    )""")


def reserve_scan_cycle(connection_factory):
    """Reserve a unique monotonic scan attempt with an atomic Postgres upsert.

    Reserved even if the later remote scan fails, to prevent another schedule
    attempt from hammering the same alphabetic stock pages.
    """
    with connection_factory() as conn:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO public.sentinel_stock_cursor
                (id,next_cycle,last_reserved_at) VALUES (1,1,NOW())
                ON CONFLICT (id) DO UPDATE
                SET next_cycle=public.sentinel_stock_cursor.next_cycle+1,
                    last_reserved_at=NOW()
                RETURNING next_cycle-1 AS cycle_index""")
            row = cur.fetchone()
    if not isinstance(row, dict) or type(row.get("cycle_index")) is not int:
        raise RuntimeError("Stock rotation cursor reservation failed")
    return row["cycle_index"]


def _timestamp(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value.astimezone(timezone.utc)


def _nonnegative(value, maximum=1_000_000):
    return value if type(value) is int and 0 <= value <= maximum else None


def coverage_report(rows, *, now=None):
    """Summarize only recorded scans in the last 24h.

    Page coverage is directory-page sampling, not percentage of stocks
    having technical analysis; those are shown separately.
    """
    now = now or datetime.now(timezone.utc)
    if _timestamp(now) is None:
        raise ValueError("Timezone-aware report timestamp required")
    eligible = []
    for raw in rows[:MAX_ROWS]:
        if not isinstance(raw, dict):
            continue
        stamp = _timestamp(raw.get("recorded_at"))
        payload = raw.get("payload")
        if (stamp is None or not isinstance(payload, dict) or stamp > now
                or now - stamp > HISTORY_WINDOW):
            continue
        eligible.append((stamp, payload))
    eligible.sort(reverse=True, key=lambda x: x[0])
    if not eligible:
        return {
            "status": "no_scans", "last_scan_at": None,
            "last_scan_age_minutes": None, "scans_recorded_24h": 0,
            "latest_scan_completeness": "unavailable",
            "directory_pages_touched_24h": None,
            "directory_pages_total": None,
            "directory_page_sampling_pct_24h": None,
            "unique_history_symbols_24h": None,
            "history_analyses_24h": None,
            "snapshot_symbols_requested_24h": None,
            "unique_snapshots_received_24h": None,
            "snapshot_response_coverage_pct_24h": None,
            "broad_universe_count": None,
            "prefilter_passes_24h": None,
            "last_scan_snapshot_requested": None,
            "last_scan_snapshot_received": None,
            "last_scan_prefilter_valid": None,
            "provider_data_verified": False,
            "scope": "sampled_rolling_directory_not_market_wide",
        }
    newest_time, newest_payload = eligible[0]
    age_minutes = int((now - newest_time).total_seconds() // 60)
    last_coverage = newest_payload.get("coverage") or {}
    completeness = newest_payload.get("status", "unknown")
    total_pages = _nonnegative(last_coverage.get("directory_pages_total"), 5000)
    pages = set()
    analyzed = set()
    snapshots_observed = set()
    broad_universe_sizes = set()
    broad_scan_count = 0
    prefilter_passes = 0
    history_total = 0
    snapshot_total = 0
    records_with_metadata = 0
    for stamp, payload in eligible:
        coverage = payload.get("coverage")
        if not isinstance(coverage, dict):
            continue  # Legacy scans must not invent history coverage.
        records_with_metadata += 1
        offsets = coverage.get("sampled_page_offsets") or []
        if isinstance(offsets, list):
            for offset in offsets[:12]:
                if type(offset) is int and 0 <= offset and offset % PAGE_SIZE == 0:
                    pages.add(offset)
        names = coverage.get("analyzed_symbols") or []
        if isinstance(names, list):
            for symbol in names[:24]:
                if isinstance(symbol, str) and SYMBOL.fullmatch(symbol):
                    analyzed.add(symbol)
        if payload.get("discovery_mode") == "1.6.0":
            broad_scan_count += 1
            size = _nonnegative(coverage.get("eligible_universe_count"), 50000)
            if size is not None and size > 0:
                broad_universe_sizes.add(size)
            else:
                broad_universe_sizes.add(None)
            observed_symbols = coverage.get("snapshot_symbols_observed")
            if isinstance(observed_symbols, list):
                for symbol in observed_symbols[:500]:
                    if isinstance(symbol, str) and SYMBOL.fullmatch(symbol):
                        snapshots_observed.add(symbol)
            passed = _nonnegative(coverage.get("snapshot_valid_prefilter_count"), 500)
            prefilter_passes += passed or 0
        value = _nonnegative(coverage.get("analyzed_count"))
        history_total += value or 0
        requested = _nonnegative(coverage.get("snapshot_symbols_requested"))
        snapshot_total += requested or 0
    # A changed eligible directory size invalidates a precise ratio.
    all_totals = {
        _nonnegative((payload.get("coverage") or {}).get("directory_pages_total"), 5000)
        for _, payload in eligible
        if isinstance(payload.get("coverage"), dict)
    }
    if total_pages is None or total_pages == 0 or (all_totals - {None}) != {total_pages}:
        page_coverage = None
    else:
        page_coverage = round(100 * len(pages)/total_pages, 1)
    broad_universe = next(iter(broad_universe_sizes)) if (
        broad_scan_count and len(broad_universe_sizes) == 1
        and None not in broad_universe_sizes
    ) else None
    # A rolling snapshot view is not the same as the tradable market feed.
    # Show a ratio only when every broad run's directory denominator agrees.
    broad_pct = round(100*len(snapshots_observed)/broad_universe, 1) if (
        broad_universe is not None and len(snapshots_observed) <= broad_universe
    ) else None
    last_broad = newest_payload.get("discovery_mode") == "1.6.0"
    return {
        "status": "fresh" if age_minutes <= 45 else "stale",
        "last_scan_at": newest_time.isoformat(),
        "last_scan_age_minutes": age_minutes,
        "latest_scan_completeness": str(completeness)[:32],
        "scans_recorded_24h": len(eligible),
        "scans_with_coverage_metadata": records_with_metadata,
        "directory_pages_touched_24h": len(pages) if records_with_metadata else None,
        "directory_pages_total": total_pages if records_with_metadata else None,
        "directory_page_sampling_pct_24h": page_coverage,
        "unique_history_symbols_24h": len(analyzed) if records_with_metadata else None,
        "history_analyses_24h": history_total if records_with_metadata else None,
        "snapshot_symbols_requested_24h": snapshot_total if records_with_metadata else None,
        "unique_snapshots_received_24h": len(snapshots_observed) if broad_scan_count else None,
        "snapshot_response_coverage_pct_24h": broad_pct,
        "broad_universe_count": broad_universe,
        "prefilter_passes_24h": prefilter_passes if broad_scan_count else None,
        "broad_scans_recorded_24h": broad_scan_count,
        "last_scan_snapshot_requested": (
            _nonnegative(last_coverage.get("snapshot_symbols_requested"), 500)
            if last_broad else None),
        "last_scan_snapshot_received": (
            _nonnegative(last_coverage.get("snapshot_symbols_received"), 500)
            if last_broad else None),
        "last_scan_prefilter_valid": (
            _nonnegative(last_coverage.get("snapshot_valid_prefilter_count"), 500)
            if last_broad else None),
        "provider_data_verified": records_with_metadata > 0,
        "scope": "sampled_rolling_directory_not_market_wide",
        "note": (
            "Snapshot-received counts require returned provider records; "
            "market directory size is not a promise of price-feed coverage. "
            "Snapshot rank is heuristic, not a prediction. "
            "Directory pages touched are not stocks fully analyzed. "
            "Daily-history analyses are counted only after valid market bars. "
            "Snapshot counts are requested, not confirmed accessible. "
            "Scheduled scans are best-effort; recent data may still have "
            "outdated daily candles or a partial IEX feed."
        ),
    }
