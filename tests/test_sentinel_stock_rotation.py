"""Deterministic, offline tests for rotating market sample and truthful coverage."""
import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from liquidity_first_discovery import discover_liquidity
from sentinel_stock_rotation import (
    PAGE_SIZE, create_rotation_table, reserve_scan_cycle, coverage_report,
)
from sentinel_stocks import summarize


class _DB:
    def __init__(self):
        self.sequence=0
        self.sql=[]
    def __call__(self): return self
    def __enter__(self): return self
    def __exit__(self, *_): return False
    def cursor(self): return self
    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        if "RETURNING next_cycle-1" in sql:
            self.sequence += 1
    def fetchone(self): return {"cycle_index": self.sequence-1}


class RotationTests(unittest.TestCase):
    def test_cursor_schema_and_atomic_reservation(self):
        db=_DB()
        create_rotation_table(db)
        self.assertIn("PRIMARY KEY", db.sql[0][0])
        self.assertIn("next_cycle", db.sql[0][0])
        self.assertEqual(reserve_scan_cycle(db),0)
        self.assertEqual(reserve_scan_cycle(db),1)
        self.assertEqual(reserve_scan_cycle(db),2)
        self.assertTrue(all("ON CONFLICT" in sql and "RETURNING" in sql
                            for sql,_ in db.sql[1:]))

    def test_discovery_shifts_page_selection_not_broker_permission(self):
        async def universe(*, limit, offset):
            page=offset//PAGE_SIZE
            # Each of the 25 pages has a unique ordinary four-letter stock.
            ticker=chr(65 + page) + "AAA"
            return {"total_eligible": 2500, "assets": [{
                "symbol":ticker, "name":"Example corporation"
            }]}
        async def snapshots(symbols):
            return {s:{"dailyBar":{"c":25,"v":80000}} for s in symbols}
        async def candles(**kwargs):
            return {"bars":[]}
        async def run(cycle):
            with patch("liquidity_first_discovery.market_universe",
                       new_callable=AsyncMock, side_effect=universe), \
                 patch("liquidity_first_discovery.fetch_snapshots",
                       new_callable=AsyncMock, side_effect=snapshots), \
                 patch("liquidity_first_discovery.fetch_bars",
                       new_callable=AsyncMock, side_effect=candles):
                return await discover_liquidity(
                    limit=12, offset=0, include_no_setup=False, cycle_index=cycle
                )
        zero=asyncio.run(run(0))
        next_cycle=asyncio.run(run(1))
        end=asyncio.run(run(25))  # modulo wraps correctly
        self.assertEqual(zero["rotation_start_offset"],0)
        self.assertEqual(next_cycle["rotation_start_offset"],100)
        self.assertEqual(end["rotation_start_offset"],0)
        self.assertEqual(end["rotation_row_shift"],30)
        self.assertNotEqual(zero["sampled_page_offsets"],
                            next_cycle["sampled_page_offsets"])
        self.assertEqual(zero["directory_pages_total"],25)
        self.assertLessEqual(zero["snapshot_symbols_requested"],120)
        self.assertLessEqual(zero["history_requests_attempted"],24)
        self.assertEqual(zero["analyzed_symbols"],[])
        self.assertFalse(zero["trading_enabled"])
        self.assertFalse(next_cycle["autopilot_enabled"])

    def test_summarize_retains_audit_but_not_fake_full_market_claim(self):
        raw={
            "status":"partial",
            "ranked_candidates":[{"symbol":"AAPL","stage":"watch"}],
            "total_eligible":3500,"directory_pages_total":35,
            "rotation_cycle":11,"rotation_start_offset":1100,
            "sampled_page_offsets":[1100,1900,2700,400],
            "directory_records_examined":400,
            "snapshot_symbols_requested":120,
            "history_requests_attempted":24,
            "analyzed_count":12,"analyzed_symbols":["AAPL","TSLA"],
            "candidate_count":1,
        }
        saved=summarize(raw)
        self.assertEqual(saved["coverage"]["rotation_cycle"],11)
        self.assertEqual(saved["coverage"]["directory_pages_total"],35)
        self.assertEqual(saved["coverage"]["analyzed_symbols"],["AAPL","TSLA"])
        self.assertTrue(saved["research_only"])
        self.assertFalse(saved["trading_enabled"])

    def test_window_tracks_verified_history_not_snapshot_requests(self):
        now=datetime(2026,11,19,20,0,tzinfo=timezone.utc)
        def scan(minutes, offsets, names, count, legacy=False):
            payload={"status":"complete","analyzed_count":count}
            if not legacy:
                payload["coverage"]={
                    "directory_pages_total":25,
                    "sampled_page_offsets":offsets,
                    "analyzed_count":count,
                    "analyzed_symbols":names,
                    "snapshot_symbols_requested":120,
                }
            return {"recorded_at":now-timedelta(minutes=minutes),
                    "payload":payload}
        rows=[
            scan(4,[0,600,1200,1800],["AAPL","MSFT"],2),
            scan(19,[100,700,1200,1900],["MSFT","NVDA"],2),
            scan(34,[0,600,1200,1800],[],0,legacy=True),
            scan(1800,[200,800],["TSLA"],1),
        ]
        report=coverage_report(rows,now=now)
        self.assertEqual(report["status"],"fresh")
        self.assertEqual(report["scans_recorded_24h"],3)
        self.assertEqual(report["scans_with_coverage_metadata"],2)
        self.assertEqual(report["unique_history_symbols_24h"],3)
        self.assertEqual(report["history_analyses_24h"],4)
        self.assertEqual(report["snapshot_symbols_requested_24h"],240)
        self.assertEqual(report["directory_pages_touched_24h"],7)
        self.assertEqual(report["directory_page_sampling_pct_24h"],28)
        self.assertEqual(report["scope"],"sampled_rolling_directory_not_market_wide")

    def test_health_monitor_fails_closed_on_stale_or_missing_data(self):
        from pathlib import Path
        workflow=(Path(".github/workflows/sentinel-stock-health.yml")
                  .read_text(encoding="utf-8"))
        self.assertIn('cron: "13,43 * * * *"', workflow)
        self.assertIn("/api/sentinel/stocks/coverage", workflow)
        self.assertIn("SENTINEL_EDGE_TOKEN", workflow)
        self.assertIn("status!='fresh'", workflow)
        self.assertIn("age>45", workflow)
        self.assertIn("metadata<1", workflow)
        self.assertNotIn("experimental-tick", workflow)

    def test_stale_and_empty_coverage_never_look_fresh(self):
        now=datetime(2026,11,19,20,0,tzinfo=timezone.utc)
        self.assertEqual(coverage_report([],now=now)["status"],"no_scans")
        stale=coverage_report([
            {"recorded_at":now-timedelta(minutes=65),
             "payload":{"status":"partial"}}
        ],now=now)
        self.assertEqual(stale["status"],"stale")
        self.assertIsNone(stale["unique_history_symbols_24h"])
        self.assertIsNone(stale["directory_page_sampling_pct_24h"])


if __name__=="__main__":
    unittest.main()
