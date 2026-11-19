import unittest
from paper_order_gates import evaluate_paper_entry


def check(**overrides):
    data=dict(symbol="SPY",entry=100.,stop=98.,target=104.,equity=10000.,
        buying_power=10000.,open_positions=0,daily_realized_pnl=0.,
        existing_symbol_exposure=False,confirmed_signal=True,strategy_validated=True,
        paper_enabled=True,market_open=True)
    data.update(overrides)
    return evaluate_paper_entry(**data)


class PaperOrderGateTests(unittest.TestCase):
    def test_approved_position_is_risk_capped(self):
        d=check()
        self.assertTrue(d.approved)
        self.assertEqual(d.quantity,20)
        self.assertEqual(d.planned_risk,40.)

    def test_disabled_by_default_gate(self):
        d=check(paper_enabled=False)
        self.assertFalse(d.approved)
        self.assertIn("paper_execution_disabled",d.reasons)

    def test_no_unvalidated_signal(self):
        self.assertFalse(check(confirmed_signal=False).approved)
        self.assertFalse(check(strategy_validated=False).approved)

    def test_no_duplicate_or_over_capacity(self):
        self.assertFalse(check(existing_symbol_exposure=True).approved)
        self.assertFalse(check(open_positions=3).approved)

    def test_daily_loss_kill_switch(self):
        self.assertFalse(check(daily_realized_pnl=-200).approved)

    def test_market_closed(self):
        self.assertFalse(check(market_open=False).approved)

    def test_insufficient_budget(self):
        self.assertFalse(check(buying_power=50).approved)

    def test_invalid_values(self):
        self.assertFalse(check(entry=float("nan")).approved)
        self.assertFalse(check(stop=100).approved)


if __name__=="__main__":
    unittest.main()
