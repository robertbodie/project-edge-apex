import unittest

from trade_validation import evaluate_closed_trades


class ValidationTests(unittest.TestCase):
    def test_no_trades(self):
        r = evaluate_closed_trades([])
        self.assertEqual(r.status, "insufficient_data")
        self.assertIsNone(r.win_rate)

    def test_profitable_sample_is_only_screen_pass(self):
        r = evaluate_closed_trades([2.0, -1.0, 2.0, -1.0], min_trades=4)
        self.assertEqual(r.status, "screen_pass")
        self.assertAlmostEqual(r.expectancy_r, 0.5)
        self.assertAlmostEqual(r.profit_factor, 2.0)
        self.assertAlmostEqual(r.win_rate, 0.5)

    def test_loss_streak_drawdown(self):
        r = evaluate_closed_trades([2.0, -1.0, -2.0, 1.0], min_trades=4)
        self.assertAlmostEqual(r.max_drawdown_r, 3.0)
        self.assertEqual(r.status, "screen_fail")

    def test_too_few_trades(self):
        r = evaluate_closed_trades([2.0, -1.0], min_trades=100)
        self.assertEqual(r.status, "insufficient_data")

    def test_no_loss_does_not_fake_infinite_factor(self):
        r = evaluate_closed_trades([1.0, 2.0], min_trades=2)
        self.assertIsNone(r.profit_factor)
        self.assertEqual(r.status, "screen_fail")

    def test_invalid_data(self):
        with self.assertRaises(ValueError):
            evaluate_closed_trades([float("nan")])
        with self.assertRaises(ValueError):
            evaluate_closed_trades([1.0], min_trades=0)


if __name__ == "__main__":
    unittest.main()
