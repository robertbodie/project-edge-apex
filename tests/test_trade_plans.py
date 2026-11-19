import unittest

from trade_plans import build_breakout_plan


class TradePlanTests(unittest.TestCase):
    def test_risk_and_notional_cap(self):
        p = build_breakout_plan(symbol="ABC", latest_close=105, resistance=100, atr=2,
                                account_equity=10000, evidence_confirmed=True,
                                backtest_validated=True)
        self.assertEqual(p.entry_trigger, 100)
        self.assertEqual(p.protective_stop, 96)
        self.assertEqual(p.target, 108)
        self.assertEqual(p.max_units, 12)
        self.assertEqual(p.max_planned_loss, 48)
        self.assertEqual(p.status, "NO_TRADE")

    def test_no_breakout_or_validation(self):
        p = build_breakout_plan(symbol="ABC", latest_close=99, resistance=100, atr=2,
                                account_equity=10000)
        self.assertTrue(any("not closed above" in x for x in p.reasons))
        self.assertTrue(any("not been validated" in x for x in p.reasons))

    def test_small_account_no_units(self):
        p = build_breakout_plan(symbol="ABC", latest_close=101, resistance=100, atr=2,
                                account_equity=100)
        self.assertEqual(p.max_units, 0)
        self.assertEqual(p.status, "NO_TRADE")

    def test_invalid_stop(self):
        with self.assertRaises(ValueError):
            build_breakout_plan(symbol="ABC", latest_close=2, resistance=2, atr=2,
                                account_equity=10000)

    def test_invalid_risk(self):
        with self.assertRaises(ValueError):
            build_breakout_plan(symbol="ABC", latest_close=105, resistance=100, atr=2,
                                account_equity=10000, risk_fraction=0.5)


if __name__ == "__main__":
    unittest.main()
