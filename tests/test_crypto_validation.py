"""Offline crypto backtest invariants and safety checks."""
import datetime as dt
import unittest

from crypto_validation import backtest, validate_candles, HOLD_BARS

NOW = dt.datetime(2026, 11, 18, 12, tzinfo=dt.timezone.utc)


def bars(n=240, step=0.2):
    start = int(NOW.timestamp()) - n * 3600
    return [[start + i * 3600, 99 + i * step, 101 + i * step,
             100 + i * step, 100 + i * step, 100 + i] for i in range(n)]


class ValidationTests(unittest.TestCase):
    def test_sufficient_sample_and_benchmark(self):
        result = backtest(bars(), NOW)
        self.assertEqual(result["history_bars"], 240)
        self.assertEqual(result["holding_hours"], HOLD_BARS)
        self.assertIsInstance(result["buy_hold_net_pct"], float)
        self.assertGreaterEqual(result["trade_count"], 0)

    def test_evidence_and_robustness_diagnostics(self):
        result = backtest(bars(), NOW)
        self.assertIn(result["evidence_status"], ("insufficient_trades", "exploratory_only"))
        self.assertEqual(result["trade_exposure_hours"], result["trade_count"] * HOLD_BARS)
        split = result["chronological_split_diagnostic"]
        self.assertEqual(split["first_half"]["trade_count"] + split["second_half"]["trade_count"], result["trade_count"])
        self.assertTrue(result["max_trade_only_drawdown_pct"] is None or result["max_trade_only_drawdown_pct"] >= 0)

    def test_flat_market_does_not_claim_proven_edge(self):
        result = backtest(bars(step=0), NOW)
        self.assertEqual(result["trade_count"], 0)
        self.assertEqual(result["evidence_status"], "insufficient_trades")
        self.assertIsNone(result["max_trade_only_drawdown_pct"])

    def test_unordered_provider_candles(self):
        self.assertEqual(backtest(list(reversed(bars())), NOW)["history_bars"], 240)

    def test_missing_bar_is_rejected(self):
        sample = bars()
        sample.pop(100)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            backtest(sample, NOW)

    def test_stale_sample_is_rejected(self):
        sample = bars()
        for candle in sample:
            candle[0] -= 5 * 3600
        with self.assertRaisesRegex(ValueError, "Stale"):
            backtest(sample, NOW)

    def test_insufficient_sample_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            backtest(bars(80), NOW)

    def test_bad_data_is_not_imputed(self):
        sample = bars()
        sample[110][4] = float("nan")
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            validate_candles(sample, NOW)

    def test_trades_only_after_signal(self):
        result = backtest(bars(step=0.5), NOW)
        for trade in result["trades"]:
            signal = dt.datetime.fromisoformat(trade["signal_time"])
            entry = dt.datetime.fromisoformat(trade["entry_time"])
            exit_time = dt.datetime.fromisoformat(trade["exit_time"])
            self.assertGreaterEqual(entry, signal)
            self.assertEqual((exit_time - entry).total_seconds(), HOLD_BARS * 3600)

    def test_no_future_candle_can_change_past_trade(self):
        sample = bars()
        original = backtest(sample, NOW)
        # Last bar's close may affect benchmark but not earlier completed trades.
        changed = [x.copy() for x in sample]
        changed[-1][4] += 0.5
        changed[-1][2] += 0.5
        revised = backtest(changed, NOW)
        self.assertEqual(original["trades"], revised["trades"])


if __name__ == "__main__":
    unittest.main()
