import unittest
from paper_autopilot_controller import propose_paper_order


def snapshot():
    return {"mode":"ALPACA_PAPER","account":{"equity":"10000","buying_power":"10000"},
            "positions":[],"open_orders":[],"clock":{"is_open":True}}


def signal():
    return {"symbol":"SPY","entry":100,"stop":98,"target":104,"confirmed":True}


def propose(**changes):
    args=dict(signal=signal(),snapshot=snapshot(),paper_enabled=True,
        strategy_validated=True,daily_realized_pnl=0,session_key="2026-11-18:SPY:1Day")
    args.update(changes)
    return propose_paper_order(**args)


class PaperAutopilotControllerTests(unittest.TestCase):
    def test_approved_bracket(self):
        p=propose()
        self.assertTrue(p.approved)
        self.assertEqual(p.order["qty"],"20")
        self.assertEqual(p.order["order_class"],"bracket")

    def test_deterministic_idempotency(self):
        self.assertEqual(propose().order["client_order_id"],propose().order["client_order_id"])

    def test_default_disabled(self):
        self.assertFalse(propose_paper_order(signal=signal(),snapshot=snapshot()).approved)

    def test_no_daily_pnl_no_trade(self):
        self.assertIn("daily_realized_pnl_unavailable",propose(daily_realized_pnl=None).reasons)

    def test_duplicate_position_and_pending_order(self):
        for field in ("positions","open_orders"):
            state=snapshot()
            state[field]=[{"symbol":"SPY"}]
            self.assertFalse(propose(snapshot=state).approved)

    def test_fail_closed_market_and_account(self):
        state=snapshot()
        state["clock"]["is_open"]=False
        self.assertFalse(propose(snapshot=state).approved)
        state=snapshot()
        state["account"].pop("equity")
        self.assertFalse(propose(snapshot=state).approved)

    def test_unconfirmed_signal(self):
        x=signal()
        x["confirmed"]=False
        self.assertFalse(propose(signal=x).approved)

    def test_daily_loss_limit(self):
        self.assertFalse(propose(daily_realized_pnl=-200).approved)


if __name__=="__main__":
    unittest.main()
