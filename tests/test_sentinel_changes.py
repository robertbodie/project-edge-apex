import unittest
from datetime import datetime, timedelta, timezone
from sentinel_changes import compare_scans

NOW = datetime(2026, 11, 18, 18, tzinfo=timezone.utc)


def scan(age, rows):
    return {"retrieved_at": (NOW-timedelta(hours=age)).isoformat(), "assets": rows}


def asset(pair, score, label="no_setup", status="analyzed"):
    return {"pair": pair, "conditions_met": score, "classification": label, "status": status}


class SentinelChangeTests(unittest.TestCase):
    def test_meaningful_score_change(self):
        result = compare_scans(scan(2, [asset("BTC-USD", 1)]),
                               scan(1, [asset("BTC-USD", 4)]), now=NOW)
        self.assertEqual(result["change_count"], 1)
        self.assertEqual(result["changes"][0]["score_delta"], 3)
        self.assertFalse(result["trading_enabled"])

    def test_noise_ignored(self):
        result = compare_scans(scan(2, [asset("BTC-USD", 2)]),
                               scan(1, [asset("BTC-USD", 3)]), now=NOW)
        self.assertEqual(result["changes"], [])

    def test_classification_change(self):
        result = compare_scans(scan(2, [asset("ETH-USD", 2)]),
                               scan(1, [asset("ETH-USD", 2, "positive_momentum")]), now=NOW)
        self.assertEqual(result["changes"][0]["reason"], "classification_changed")

    def test_unavailable_or_new_asset_not_alerted(self):
        result = compare_scans(scan(2, [asset("BTC-USD", 1), asset("ETH-USD", 1)]),
                               scan(1, [asset("BTC-USD", 5, status="unavailable"), asset("DOGE-USD", 5)]), now=NOW)
        self.assertEqual(result["change_count"], 0)

    def test_stale_and_reverse_time_rejected(self):
        with self.assertRaises(ValueError):
            compare_scans(scan(5, []), scan(4, []), now=NOW)
        with self.assertRaises(ValueError):
            compare_scans(scan(1, []), scan(2, []), now=NOW)


if __name__ == "__main__":
    unittest.main()
