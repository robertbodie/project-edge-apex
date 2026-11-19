import unittest
from datetime import datetime, timedelta, timezone
from apex_intelligence_brief import build_persisted_brief


class PersistedBriefTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)

    def stock(self, minutes=10, candidates=None):
        return {
            "recorded_at": self.now - timedelta(minutes=minutes),
            "payload": {
                "analyzed_count": 12,
                "candidate_count": len(candidates or []),
                "candidates": candidates or [],
            },
        }

    def crypto(self, minutes=10):
        return {
            "retrieved_at": self.now - timedelta(minutes=minutes),
            "payload": {
                "analyzed_count": 2,
                "assets": [
                    {"pair": "BTC-USD", "status": "analyzed",
                     "classification": "positive_momentum",
                     "conditions_met": 3, "conditions_total": 5},
                ],
            },
        }

    def test_no_stored_scans_no_fabricated_signals(self):
        result = build_persisted_brief(now=self.now)
        self.assertEqual(result["status"], "stale_or_missing")
        self.assertEqual(result["stock"]["status"], "no_scans")
        self.assertEqual(result["crypto"]["status"], "no_scans")
        self.assertFalse(result["trading_instruction"])

    def test_fresh_stored_data_has_provenance_and_never_confirms_execution(self):
        candidate = {
            "symbol": "AAPL",
            "stage": "watch",
            "research_brief": {
                "status": "ai_generated_unverified_interpretation",
                "summary": "Watch the resistance level; not a recommendation.",
            },
        }
        result = build_persisted_brief(self.stock(candidates=[candidate]), self.crypto(), now=self.now)
        self.assertEqual(result["status"], "fresh")
        self.assertEqual(result["stock"]["candidate_count"], 1)
        self.assertEqual(result["stock"]["candidates"][0]["research_provenance"], "GROQ_UNVERIFIED")
        self.assertFalse(result["stock"]["candidates"][0]["execution_confirmed"])
        self.assertEqual(result["crypto"]["assets"][0]["pair"], "BTC-USD")
        self.assertTrue(all(step["state"] != "approved" for step in result["plan"]))

    def test_stale_stock_threshold_and_attached_coverage(self):
        stale_stock = self.stock(minutes=60)
        report = {
            "status":"stale",
            "last_scan_age_minutes":60,
            "unique_history_symbols_24h":5,
            "directory_pages_touched_24h":8,
        }
        d=build_persisted_brief(stale_stock,self.crypto(),
                                now=self.now,stock_coverage=report)
        self.assertEqual(d["stock"]["status"],"stale")
        self.assertEqual(d["status"],"partial")
        self.assertEqual(d["stock"]["rolling_coverage_24h"],report)

    def test_old_stored_results_marked_stale(self):
        result = build_persisted_brief(self.stock(minutes=400), self.crypto(minutes=200), now=self.now)
        self.assertEqual(result["status"], "stale_or_missing")
        self.assertEqual(result["stock"]["status"], "stale")
        self.assertEqual(result["crypto"]["status"], "stale")
        self.assertIn("stale", result["summary"])

    def test_crypto_only_is_partial(self):
        result = build_persisted_brief(None, self.crypto(), now=self.now)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["stock"]["status"], "no_scans")

    def test_invalid_snapshot_does_not_forge_empty_scan(self):
        with self.assertRaises(ValueError):
            build_persisted_brief({"recorded_at": self.now,
                                   "payload": []}, None, now=self.now)


if __name__ == "__main__":
    unittest.main()
