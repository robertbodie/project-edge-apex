"""Offline crypto backtest invariants and safety checks."""
import datetime as dt
import unittest

from crypto_validation import backtest, validate_candles, HOLD_BARS, history_windows, fetch_extended_history, classify_market_regime, summarize_regimes, chronological_evaluation_partition

NOW = dt.datetime(2026, 11, 18, 12, tzinfo=dt.timezone.utc)


def bars(n=240, step=0.2):
    start = int(NOW.timestamp()) - n * 3600
    return [[start + i * 3600, 99 + i * step, 101 + i * step,
             100 + i * step, 100 + i * step, 100 + i] for i in range(n)]


class ValidationTests(unittest.TestCase):
    def test_regime_classification_uses_trailing_prices(self):
        self.assertEqual(classify_market_regime([100] * 73), "sideways")
        self.assertEqual(classify_market_regime([100] * 72 + [104]), "bullish")
        self.assertEqual(classify_market_regime([100] * 72 + [96]), "bearish")
        self.assertEqual(classify_market_regime([100] * 72), "insufficient_history")

    def test_regime_summary_handles_sparse_samples(self):
        sample = [{"market_regime": "bullish", "net_return_pct": 2.0},
                  {"market_regime": "bearish", "net_return_pct": -1.0}]
        summary = summarize_regimes(sample)
        self.assertEqual(summary["bullish"]["trade_count"], 1)
        self.assertEqual(summary["bearish"]["win_rate_pct"], 0.0)
        self.assertIsNone(summary["sideways"]["mean_trade_net_pct"])
        self.assertEqual(summary["bullish"]["evidence_status"], "insufficient_trades")

    def test_backtest_regime_counts_match_trades(self):
        result = backtest(bars(), NOW)
        self.assertEqual(sum(x["trade_count"] for x in result["market_regime_summary"].values()), result["trade_count"])

    def test_partition_reconciles_trades_and_excludes_crossing(self):
        report = backtest(bars(n=720), NOW)
        partition = report["chronological_evaluation_partition"]
        self.assertFalse(partition["independent_holdout"])
        self.assertFalse(partition["parameters_fitted_on_earlier_period"])
        self.assertEqual(
            partition["earlier_period"]["trade_count"]
            + partition["later_period"]["trade_count"]
            + partition["excluded_boundary_crossing_trades"],
            report["trade_count"],
        )

    def test_partition_does_not_assign_boundary_crossing_trade(self):
        sample = bars(n=240)
        boundary = sample[int(len(sample) * 0.7)][0]
        trade = {
            "entry_time": dt.datetime.fromtimestamp(boundary - 3600, dt.timezone.utc).isoformat(),
            "exit_time": dt.datetime.fromtimestamp(boundary + 3600, dt.timezone.utc).isoformat(),
            "net_return_pct": 1.0,
        }
        result = chronological_evaluation_partition([trade], sample)
        self.assertEqual(result["excluded_boundary_crossing_trades"], 1)
        self.assertEqual(result["earlier_period"]["trade_count"], 0)
        self.assertEqual(result["later_period"]["trade_count"], 0)

    def test_history_windows_cover_exact_duration(self):
        for days in (7, 14, 30):
            windows = history_windows(NOW, days)
            self.assertEqual(windows[0][0], int(NOW.timestamp()) - days * 86400)
            self.assertEqual(windows[-1][1], int(NOW.timestamp()))
            self.assertTrue(all(end - start <= 250 * 3600 for start, end in windows))
            self.assertTrue(all(a[1] == b[0] for a, b in zip(windows, windows[1:])))

    def test_extended_history_rejects_missing_provider_page(self):
        import asyncio
        class Response:
            def raise_for_status(self):
                pass
            def json(self):
                return []
        class Client:
            async def get(self, url, params):
                return Response()
        with self.assertRaisesRegex(ValueError, "Incomplete requested"):
            asyncio.run(fetch_extended_history(Client(), "BTC-USD", NOW, 7))

    def test_extended_history_rejects_conflicting_duplicates(self):
        import asyncio
        sample = bars(n=168)
        class Response:
            def raise_for_status(self):
                pass
            def json(self):
                return [sample[0], [sample[0][0], *sample[0][1:5], 999]] + sample[1:]
        class Client:
            async def get(self, url, params):
                return Response()
        with self.assertRaisesRegex(ValueError, "Conflicting duplicate"):
            asyncio.run(fetch_extended_history(Client(), "BTC-USD", NOW, 7))

    def test_extended_evidence_status_preserved_by_backtest(self):
        result = backtest(bars(step=0), NOW)
        self.assertEqual(result["evidence_status"], "insufficient_trades")

    def test_history_windows_reject_invalid_duration(self):
        with self.assertRaises(ValueError):
            history_windows(NOW, 60)

    def test_extended_history_merges_pages_without_duplicates(self):
        import asyncio
        sample = bars(n=720)
        class FakeResponse:
            def __init__(self, data):
                self.data = data
            def raise_for_status(self):
                return None
            def json(self):
                return self.data
        class FakeClient:
            async def get(self, url, params):
                start = dt.datetime.fromisoformat(params["start"]).timestamp()
                end = dt.datetime.fromisoformat(params["end"]).timestamp()
                return FakeResponse([bar for bar in sample if start <= bar[0] < end])
        result = asyncio.run(fetch_extended_history(FakeClient(), "BTC-USD", NOW, 30))
        self.assertEqual(len(result), 720)
        self.assertEqual(result[0][0], sample[0][0])
        self.assertEqual(result[-1][0], sample[-1][0])
        self.assertEqual(backtest(result, NOW)["history_bars"], 720)

    def test_extended_history_rejects_unlisted_pairs(self):
        import asyncio
        with self.assertRaises(ValueError):
            asyncio.run(fetch_extended_history(None, "FAKE-USD", NOW, 30))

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
