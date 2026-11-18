"""Offline regression tests for crypto research. Run: python -m unittest discover -s tests"""
import datetime as dt
import unittest
from crypto_research import indicators, GRANULARITY

NOW = dt.datetime(2026, 11, 18, 12, 0, tzinfo=dt.timezone.utc)


def candles(n=100, step=1.0, age_hours=0):
    end = int(NOW.timestamp()) - (1 + age_hours) * GRANULARITY
    return [[end - (n - 1 - i) * GRANULARITY, 99 + i * step,
             101 + i * step, 100 + i * step, 100 + i * step,
             100 + i] for i in range(n)]


class CryptoResearchTests(unittest.TestCase):
    def test_normal_market(self):
        result = indicators(candles(), now=NOW)
        self.assertEqual(result["sample_candles"], 100)
        self.assertEqual(result["conditions_total"], 5)
        self.assertTrue(0 <= result["rsi14"] <= 100)
        self.assertGreater(result["momentum_24h_pct"], 0)

    def test_reverse_sorted_provider_data(self):
        self.assertEqual(indicators(list(reversed(candles())), now=NOW)["close_usd"], 199)

    def test_insufficient_data_rejected(self):
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            indicators(candles(30), now=NOW)

    def test_stale_data_rejected(self):
        with self.assertRaisesRegex(ValueError, "stale"):
            indicators(candles(age_hours=5), now=NOW)

    def test_missing_recent_hours_rejected(self):
        rows = candles()
        rows.pop(-8)
        with self.assertRaisesRegex(ValueError, "Gaps"):
            indicators(rows, now=NOW)

    def test_nonfinite_and_invalid_prices_rejected(self):
        rows = candles()
        rows[-8][4] = float("nan")
        with self.assertRaisesRegex(ValueError, "Gaps"):
            indicators(rows, now=NOW)

    def test_no_data_rejected(self):
        with self.assertRaises(ValueError):
            indicators({"error": "unavailable"}, now=NOW)

    def test_incomplete_current_candle_ignored(self):
        rows = candles()
        rows.append([int(NOW.timestamp()), 1, 100000, 50, 1000, 100])
        self.assertEqual(indicators(rows, now=NOW)["close_usd"], 199)


if __name__ == "__main__":
    unittest.main()
