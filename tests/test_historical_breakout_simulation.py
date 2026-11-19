import unittest
from historical_breakout_simulation import simulate_breakouts, backtest_breakouts


def candles(count=90):
    bars=[]
    for i in range(count):
        close=100+i*.2
        bars.append({"timestamp":f"2026-01-{i:03d}", "open":close-.1,
                     "high":close+.4,"low":close-.4,"close":close,"volume":1000})
    return bars


class SimulationTests(unittest.TestCase):
    def test_no_lookahead_on_flat_series(self):
        bars=candles()
        for b in bars:
            b.update(open=100,high=101,low=99,close=100)
        self.assertEqual(simulate_breakouts(bars), [])

    def test_no_overlapping_positions(self):
        trades=simulate_breakouts(candles())
        for prev, nxt in zip(trades,trades[1:]):
            self.assertLess(prev["exit_time"],nxt["signal_time"])

    def test_insufficient_sample_is_not_success(self):
        result=backtest_breakouts(candles(40))
        self.assertEqual(result["status"],"RESEARCH_ONLY")
        self.assertEqual(result["validation"]["status"],"insufficient_data")

    def test_reject_out_of_order_candles(self):
        bars=candles()
        bars[0],bars[1]=bars[1],bars[0]
        with self.assertRaises(ValueError):
            simulate_breakouts(bars)

    def test_cost_assumptions_required(self):
        with self.assertRaises(ValueError):
            simulate_breakouts(candles(),cost_r=-1)


if __name__ == "__main__":
    unittest.main()
