import datetime as dt
import unittest
from crypto_technical import normalize_candles


class CoinbaseTechnicalCandleTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 11, 18, 20, 30, tzinfo=dt.timezone.utc)
        start = int(self.now.timestamp()) - 80 * 3600
        self.rows = [[start + i * 3600, 100+i, 102+i, 101+i, 101.5+i, 200]
                     for i in range(80)]

    def test_completed_sorted_bars(self):
        result = normalize_candles(list(reversed(self.rows)), self.now)
        self.assertEqual(len(result), 80)
        self.assertEqual(result[-1]["timestamp"], self.rows[-1][0])

    def test_stale_rejected(self):
        with self.assertRaises(ValueError):
            normalize_candles(self.rows[:55], self.now)

    def test_recent_gap_rejected(self):
        with self.assertRaises(ValueError):
            normalize_candles(self.rows[:65] + self.rows[66:], self.now)

    def test_incomplete_candle_excluded(self):
        self.rows.append([int(self.now.timestamp()), 100, 110, 101, 105, 100])
        self.assertEqual(len(normalize_candles(self.rows, self.now)), 80)


if __name__ == "__main__":
    unittest.main()
