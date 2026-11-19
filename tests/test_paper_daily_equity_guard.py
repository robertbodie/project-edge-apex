import unittest
from paper_daily_equity_guard import evaluate_daily_equity_guard


class DailyEquityGuardTests(unittest.TestCase):
    def setUp(self):
        self.account={"equity":"9950","last_equity":"10000"}

    def test_fails_closed_without_verified_cash_flows(self):
        d=evaluate_daily_equity_guard(account=self.account)
        self.assertFalse(d.permitted)
        self.assertIn("cash_flows_not_verified",d.reasons)

    def test_small_drawdown_with_verified_flows(self):
        d=evaluate_daily_equity_guard(account=self.account,cash_flows_verified=True)
        self.assertTrue(d.permitted)
        self.assertEqual(d.equity_change,-50)

    def test_limit_reached(self):
        d=evaluate_daily_equity_guard(account={"equity":"9800","last_equity":"10000"},cash_flows_verified=True)
        self.assertFalse(d.permitted)
        self.assertIn("daily_equity_loss_limit",d.reasons)

    def test_deposit_cannot_mask_loss(self):
        d=evaluate_daily_equity_guard(account={"equity":"10300","last_equity":"10000"},
            cash_flows_verified=True,net_cash_flow=500)
        self.assertFalse(d.permitted)

    def test_missing_last_equity(self):
        self.assertFalse(evaluate_daily_equity_guard(account={"equity":"10000"},cash_flows_verified=True).permitted)

    def test_nonfinite_rejected(self):
        self.assertFalse(evaluate_daily_equity_guard(account={"equity":"nan","last_equity":"10000"},cash_flows_verified=True).permitted)


if __name__=="__main__":
    unittest.main()
