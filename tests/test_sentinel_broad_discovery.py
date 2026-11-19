"""Offline regression for rolling broad-universe snapshot → history funnel."""
import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import HTTPException

from sentinel_broad_discovery import (
    BROAD_SYMBOLS_PER_RUN, SNAPSHOT_CHUNK, MAX_HISTORY_REQUESTS,
    TARGET_TECHNICAL_ANALYSES, rolling_window, snapshot_priority,
    broad_priority_discovery,
)
from sentinel_stocks import summarize
from sentinel_stock_rotation import coverage_report


UTC = timezone.utc
NOW = datetime(2026,11,19,20,0,tzinfo=UTC)


def symbols(n):
    result = []
    for number in range(n):
        a = (number // (26*26)) % 26
        b = (number // 26) % 26
        c = number % 26
        result.append("A"+chr(65+a)+chr(65+b)+chr(65+c))
    return sorted(result)


def snap(c=25, v=85000, prev_c=24, prev_v=50000,
         at=NOW):
    return {
        "dailyBar":{"c":c, "v":v,"t":at.isoformat()},
        "prevDailyBar":{"c":prev_c, "v":prev_v},
    }


def bars():
    start=NOW-timedelta(days=90)
    return [{
        "timestamp":(start+timedelta(days=i)).isoformat(),
        "open":40+i*.12, "high":42+i*.12,
        "low":39+i*.12, "close":40.5+i*.12, "volume":500000,
    } for i in range(90)]


def classified(candles):
    return {
        "as_of":candles[-1]["timestamp"],
        "stage":"developing","conditions_met":5,"conditions_total":6,
        "distance_to_resistance_percent":-1.2,
        "existing_breakout_strategy":{"score":80},
        "indicators":{"momentum_20_percent":3.1},
    }


class BroadDiscoveryTests(unittest.TestCase):
    def test_rotating_windows_eventually_cover_stable_entire_directory(self):
        universe=symbols(1051)
        count=(len(universe)+BROAD_SYMBOLS_PER_RUN-1)//BROAD_SYMBOLS_PER_RUN
        windows=[rolling_window(universe,i) for i in range(count)]
        self.assertEqual(count,3)
        self.assertEqual([w[0] for w in windows],[0,400,800])
        self.assertEqual(sum(len(w[1]) for w in windows),1051)
        self.assertEqual(set(sum((w[1] for w in windows),[])),set(universe))
        self.assertEqual(rolling_window(universe,count)[0],0)

    def test_snapshot_ranking_transparent_and_stale_rejection(self):
        strong=snapshot_priority("AAPL",snap(c=28,v=180000),now=NOW)
        quiet=snapshot_priority("MSFT",snap(c=24,v=51000,prev_v=100000),now=NOW)
        self.assertGreater(strong["priority_points"],quiet["priority_points"])
        self.assertEqual(strong["priority_kind"],
                         "heuristic_research_queue_not_win_probability")
        self.assertNotIn("win_probability",strong)
        self.assertIsNone(snapshot_priority(
            "AAPL",snap(at=NOW-timedelta(days=8)),now=NOW))
        self.assertIsNone(snapshot_priority(
            "AAPL",snap(at=NOW+timedelta(days=1)),now=NOW))
        self.assertIsNone(snapshot_priority(
            "AAPL",{"dailyBar":{"c":25,"v":100000}},now=NOW))
        self.assertIsNone(snapshot_priority(
            "AAPL",snap(c=float("nan")),now=NOW))

    def test_rolling_screen_to_deep_analysis_is_bounded(self):
        universe=symbols(900)
        read_history=[]
        batched=[]
        async def directory():
            return universe
        async def snapshots(chunk):
            batched.append(chunk)
            return {s:snap() for s in chunk}
        async def historical(**kwargs):
            read_history.append(kwargs["symbol"])
            return {"bars":bars(), "feed":"iex", "adjustment":"raw"}
        with patch("sentinel_broad_discovery.classify_breakout",
                   side_effect=classified):
            out=asyncio.run(broad_priority_discovery(
                cycle_index=1,universe_reader=directory,
                snapshots_reader=snapshots,bars_reader=historical,now=NOW))
        self.assertEqual(out["total_eligible"],900)
        self.assertEqual(out["rotation_start_offset"],400)
        self.assertEqual(out["rotation_group_count"],3)
        self.assertEqual(out["snapshot_symbols_requested"],400)
        self.assertEqual(out["snapshot_symbols_received"],400)
        self.assertEqual(out["snapshot_valid_prefilter_count"],400)
        self.assertEqual(out["snapshot_batches_attempted"],10)
        self.assertTrue(all(0<len(batch)<=SNAPSHOT_CHUNK for batch in batched))
        self.assertEqual(out["analyzed_count"],12)
        self.assertLessEqual(len(read_history),MAX_HISTORY_REQUESTS)
        self.assertEqual(out["candidate_count"],12)
        self.assertEqual(len(out["prefilter_top"]),10)
        self.assertFalse(out["trading_enabled"])
        self.assertFalse(out["autopilot_enabled"])
        self.assertEqual(out["decision"],"RESEARCH_ONLY")
        self.assertTrue(all("prefilter_priority" in r for r in out["ranked_candidates"]))

    def test_missing_snapshot_chunk_keeps_partial_coverage_not_fake_400(self):
        universe=symbols(80)
        async def directory():return universe
        calls=0
        async def snapshots(chunk):
            nonlocal calls
            calls+=1
            if calls==1:
                raise HTTPException(503,"Provider down")
            return {s:snap() for s in chunk}
        async def historical(**kwargs):return {"bars":bars()}
        with patch("sentinel_broad_discovery.classify_breakout",
                   side_effect=classified):
            out=asyncio.run(broad_priority_discovery(
                cycle_index=0,universe_reader=directory,
                snapshots_reader=snapshots,bars_reader=historical,now=NOW))
        self.assertEqual(out["snapshot_symbols_requested"],80)
        self.assertEqual(out["snapshot_symbols_received"],40)
        self.assertEqual(out["snapshot_batch_failures"],1)
        self.assertEqual(out["status"],"partial")

    def test_total_snapshot_failure_fails_closed_without_saved_scan(self):
        async def directory():return symbols(80)
        async def offline(chunk):raise HTTPException(503,"Provider offline")
        with self.assertRaises(HTTPException) as cm:
            asyncio.run(broad_priority_discovery(
                cycle_index=0,universe_reader=directory,
                snapshots_reader=offline,now=NOW))
        self.assertEqual(cm.exception.status_code,503)

    def test_bad_history_never_counted_as_complete(self):
        async def directory():return symbols(80)
        async def snapshots(chunk):
            return {s:snap() for s in chunk}
        async def broken(**kwargs):raise HTTPException(429,"rate limit")
        out=asyncio.run(broad_priority_discovery(
            cycle_index=0,universe_reader=directory,
            snapshots_reader=snapshots,bars_reader=broken,now=NOW))
        self.assertEqual(out["history_requests_attempted"],MAX_HISTORY_REQUESTS)
        self.assertEqual(out["analyzed_count"],0)
        self.assertEqual(out["candidate_count"],0)
        self.assertEqual(len(out["failures"]),MAX_HISTORY_REQUESTS)
        self.assertEqual(out["status"],"partial")
        self.assertEqual(out["snapshot_symbols_received"],80)

    def test_persistence_keeps_funnel_without_upgrading_to_order_approval(self):
        raw={
            "version":"1.6.0","status":"complete",
            "ranked_candidates":[{"symbol":"AAPL","stage":"developing",
                "prefilter_priority":{"priority_points":55.3}}],
            "total_eligible":9400,"rotation_cycle":4,
            "rotation_start_offset":1600,
            "rotation_group_count":24,
            "snapshot_symbols_requested":400,
            "snapshot_symbols_received":369,
            "snapshot_symbols_observed":["AAPL","MSFT","TSLA"],
            "snapshot_valid_prefilter_count":80,
            "snapshot_batch_failures":0,
            "snapshot_batches_attempted":10,
            "history_requests_attempted":22,
            "analyzed_count":12,"analyzed_symbols":["AAPL","MSFT"],
            "candidate_count":1,"directory_pages_total":94,
            "sampled_page_offsets":[1600,1700,1800,1900],
        }
        saved=summarize(raw)
        self.assertEqual(saved["discovery_mode"],"1.6.0")
        self.assertEqual(saved["coverage"]["snapshot_symbols_received"],369)
        self.assertEqual(saved["coverage"]["snapshot_valid_prefilter_count"],80)
        self.assertEqual(saved["candidates"][0]["prefilter_priority"]["priority_points"],55.3)
        self.assertFalse(saved["trading_enabled"])

    def test_24h_unique_responding_snapshots_not_request_counts(self):
        now=NOW
        def row(minutes,names,directory_size=900):
            return {
                "recorded_at":now-timedelta(minutes=minutes),
                "payload":{
                    "discovery_mode":"1.6.0","status":"partial",
                    "coverage":{
                        "eligible_universe_count":directory_size,
                        "directory_pages_total":9,
                        "sampled_page_offsets":[0,100,200,300],
                        "snapshot_symbols_requested":400,
                        "snapshot_symbols_received":len(names),
                        "snapshot_symbols_observed":names,
                        "snapshot_valid_prefilter_count":len(names)-1,
                        "analyzed_count":2,
                        "analyzed_symbols":names[:2],
                    },
                },
            }
        r=coverage_report([
            row(5,["AAPL","MSFT","NVDA"]),
            row(20,["MSFT","TSLA","META"]),
        ],now=now)
        self.assertEqual(r["snapshot_symbols_requested_24h"],800)
        self.assertEqual(r["unique_snapshots_received_24h"],5)
        self.assertEqual(r["broad_universe_count"],900)
        self.assertEqual(r["snapshot_response_coverage_pct_24h"],0.6)
        self.assertEqual(r["last_scan_snapshot_received"],3)
        self.assertEqual(r["unique_history_symbols_24h"],3)
        inconsistent=coverage_report([
            row(5,["AAPL"],900),row(15,["MSFT"],901)
        ],now=now)
        self.assertIsNone(inconsistent["snapshot_response_coverage_pct_24h"])
        self.assertIsNone(inconsistent["broad_universe_count"])


if __name__=="__main__":
    unittest.main()
