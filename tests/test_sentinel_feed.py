import unittest
from datetime import datetime, timedelta, timezone
from sentinel_history import build_feed

NOW = datetime(2026, 11, 18, 20, tzinfo=timezone.utc)


def row(i, hours, score, label="no_setup"):
    time = NOW - timedelta(hours=hours)
    return {"id": i, "retrieved_at": time,
            "payload": {"retrieved_at": time.isoformat(), "assets": [
                {"pair": "BTC-USD", "status": "analyzed",
                 "conditions_met": score, "classification": label}]}}


class SentinelFeedTests(unittest.TestCase):
    def test_empty_and_first_scan(self):
        self.assertEqual(build_feed([], now=NOW)["status"], "no_scans")
        self.assertEqual(build_feed([row(1, 1, 2)], now=NOW)["status"], "awaiting_second_scan")

    def test_real_change_includes_evidence(self):
        result = build_feed([row(2, 1, 4), row(1, 2, 1)], now=NOW)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["source"], "Coinbase Exchange public hourly candles")
        self.assertTrue(result["items"][0]["not_a_recommendation"])

    def test_minor_change_suppressed(self):
        self.assertEqual(build_feed([row(2, 1, 3), row(1, 2, 2)],
                                    now=NOW)["items"], [])

    def test_stale_latest_scan_has_no_items(self):
        result = build_feed([row(2, 5, 5), row(1, 6, 1)], now=NOW)
        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["items"], [])


if __name__ == "__main__":
    unittest.main()
