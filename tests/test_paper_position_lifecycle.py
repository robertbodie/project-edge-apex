import unittest
from paper_position_lifecycle import (
    open_paper_position, evaluate_paper_candle, close_paper_position,
    paper_position_summary,
)


def position():
    return open_paper_position(symbol="SPY", quantity=10, entry_price=100,
        stop=98, target=104, max_risk_dollars=50, max_notional_dollars=2000)


class PaperLifecycleTests(unittest.TestCase):
    def test_open_position_no_orders(self):
        p = position()
        self.assertEqual(p.status, "OPEN")
        self.assertFalse(paper_position_summary(p)["broker_orders_enabled"])

    def test_reject_excessive_risk(self):
        with self.assertRaises(ValueError):
            open_paper_position(symbol="SPY", quantity=100, entry_price=100,
                stop=98, target=104, max_risk_dollars=50, max_notional_dollars=20000)

    def test_stop_wins_intrabar_tie(self):
        p = evaluate_paper_candle(position(), opening=100, high=105, low=97, closing=101)
        self.assertEqual(p.exit_reason, "STOP")
        self.assertEqual(p.exit_price, 98)

    def test_gap_can_exceed_risk(self):
        p = evaluate_paper_candle(position(), opening=95, high=97, low=94, closing=96)
        self.assertEqual(p.exit_reason, "STOP_GAP")
        self.assertAlmostEqual(paper_position_summary(p)["gross_r"], -2.5)

    def test_manual_close(self):
        p = close_paper_position(position(), exit_price=103)
        self.assertEqual(paper_position_summary(p)["gross_pnl"], 30)
        with self.assertRaises(ValueError):
            close_paper_position(p, exit_price=104)

    def test_no_exit_without_trigger(self):
        self.assertEqual(evaluate_paper_candle(position(), opening=100, high=103, low=99, closing=101).status, "OPEN")

    def test_reject_invalid_candle(self):
        with self.assertRaises(ValueError):
            evaluate_paper_candle(position(), opening=100, high=99, low=98, closing=100)


if __name__ == "__main__":
    unittest.main()
