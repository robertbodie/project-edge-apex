import unittest

from paper_trade_evaluation import PaperFill, evaluate_paper_fills


class PaperEvaluationTests(unittest.TestCase):
    def test_net_costs_and_r(self):
        report = evaluate_paper_fills([
            PaperFill("SPY", 100, 104, 10, 98, 1, 1),
            PaperFill("QQQ", 100, 97, 10, 98, 1, 1),
        ], min_trades=2)
        self.assertEqual(report["total_net_pnl"], 8)
        self.assertAlmostEqual(report["closed_trades"][0]["net_r"], 1.9)
        self.assertAlmostEqual(report["closed_trades"][1]["net_r"], -1.6)
        self.assertFalse(report["broker_orders_enabled"])

    def test_no_fills(self):
        report = evaluate_paper_fills([])
        self.assertEqual(report["validation"]["status"], "insufficient_data")

    def test_reject_invalid_stop_and_cost(self):
        with self.assertRaises(ValueError):
            PaperFill("SPY", 100, 101, 1, 100)
        with self.assertRaises(ValueError):
            PaperFill("SPY", 100, 101, 1, 98, -1)

    def test_no_boolean_quantities(self):
        with self.assertRaises(ValueError):
            PaperFill("SPY", 100, 101, True, 98)


if __name__ == "__main__":
    unittest.main()
