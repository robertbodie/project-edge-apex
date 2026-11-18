import unittest
from technical_engine import ema_series, macd, analyze_technical_bars


class TechnicalEngineTests(unittest.TestCase):
    def setUp(self):
        self.bars = [
            {"timestamp": i * 3600, "open": 100 + i, "high": 102 + i,
             "low": 99 + i, "close": 101 + i, "volume": 1000 + i}
            for i in range(80)
        ]

    def test_constant_series(self):
        self.assertEqual(ema_series([10] * 50, 12)[-1], 10)
        result = macd([10] * 50)
        self.assertAlmostEqual(result["histogram"], 0)

    def test_insufficient_macd(self):
        self.assertIsNone(macd([10] * 33))

    def test_nonfinite_series_rejected(self):
        with self.assertRaises(ValueError):
            ema_series([1, float("nan")], 2)

    def test_report_is_read_only(self):
        result = analyze_technical_bars(self.bars)
        self.assertEqual(result["ema_trend"], "bullish")
        self.assertIsNotNone(result["macd_12_26_9"])
        self.assertFalse(result["trading_enabled"])
        self.assertTrue(result["research_only"])

    def test_invalid_candles_rejected(self):
        self.bars[-1]["high"] = 0
        with self.assertRaises(ValueError):
            analyze_technical_bars(self.bars)


if __name__ == "__main__":
    unittest.main()
