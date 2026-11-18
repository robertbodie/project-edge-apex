"""Offline checks for evidence-only analyst and missing data behavior."""
import unittest

from crypto_analyst import explain_research
from crypto_validation import backtest
import datetime as dt

NOW = dt.datetime(2026, 11, 18, 12, tzinfo=dt.timezone.utc)

def bars(n=240, step=0.2):
    start = int(NOW.timestamp()) - n * 3600
    return [[start + i * 3600, 99 + i * step, 101 + i * step,
             100 + i * step, 100 + i * step, 100 + i] for i in range(n)]


class AnalystTests(unittest.TestCase):
    def test_explanations_are_grounded_and_not_ai_predictions(self):
        report = backtest(bars(), NOW)
        result = explain_research("BTC-USD", report)
        self.assertFalse(result["ai_model_used"])
        self.assertFalse(result["forecast_available"])
        self.assertFalse(result["trade_recommendation"])
        self.assertEqual(result["research"]["trade_count"], report["trade_count"])
        self.assertTrue(any(str(report["history_bars"]) in fact for fact in result["facts"]))
        self.assertTrue(any("not predictions" in warning for warning in result["warnings"]))

    def test_sparse_sample_discloses_insufficient_trades(self):
        report = backtest(bars(step=0), NOW)
        result = explain_research("BTC-USD", report)
        self.assertEqual(result["evidence_status"], "insufficient_trades")
        self.assertTrue(any("Fewer than 10" in warning for warning in result["warnings"]))
        self.assertTrue(any("No hypothetical trades" in fact for fact in result["facts"]))


if __name__ == "__main__":
    unittest.main()
