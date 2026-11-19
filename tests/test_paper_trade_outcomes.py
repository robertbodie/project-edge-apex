"""Deterministic tests for read-only broker-attributed paper trade outcomes."""
import unittest
from unittest.mock import patch

from paper_trade_outcomes import (
    reconcile_claim, reconcile_recent_paper_trades, recent_order_claims
)

def claim(symbol="AAPL", client_id="edge-paper-test-001", status="SUBMITTED",
          broker_id="paper-1"):
    return {"client_order_id":client_id, "symbol":symbol,
            "status":status, "broker_order_id":broker_id}

def bracket(*, qty="2", entry_filled="2", entry_price="100",
            legs=None, status="filled", cid="edge-paper-test-001"):
    if legs is None:
        legs=[{"id":"stop-1","symbol":"AAPL","side":"sell",
               "filled_qty":"0", "filled_avg_price":None, "status":"new"},
              {"id":"target-1","symbol":"AAPL","side":"sell",
               "filled_qty":qty, "filled_avg_price":"107", "status":"filled"}]
    return {"id":"paper-1", "client_order_id":cid, "symbol":"AAPL",
            "side":"buy","order_class":"bracket","qty":qty,
            "filled_qty":entry_filled,"filled_avg_price":entry_price,
            "status":status,"legs":legs}

class OutcomesTests(unittest.TestCase):
    def test_matched_bracket_take_profit_is_gross_only(self):
        result=reconcile_recent_paper_trades(claims_reader=lambda:[claim()],
                                              orders_reader=lambda **kw:[bracket()])
        self.assertTrue(result["read_only"])
        self.assertEqual(result["mode"],"ALPACA_PAPER")
        self.assertEqual(result["closed_trade_count"],1)
        self.assertEqual(result["matched_gross_pnl"],14)
        self.assertEqual(result["trades"][0]["state"],"CLOSED_GROSS_MATCHED")
        self.assertNotIn("net_pnl",result)
        self.assertNotIn("win_rate",result)

    def test_matched_stop_loss_is_negative(self):
        leg=[{"id":"s1","side":"sell","symbol":"AAPL","filled_qty":"2",
              "filled_avg_price":"96","status":"filled"}]
        row=reconcile_claim(claim(),{"edge-paper-test-001":[bracket(legs=leg)]})
        self.assertEqual(row["gross_realized_pnl"],-8)

    def test_unfilled_entry_never_contributes_pnl(self):
        row=reconcile_claim(claim(),{"edge-paper-test-001":[bracket(
            entry_filled="0",entry_price=None,status="new")]})
        self.assertEqual(row["state"],"ENTRY_UNFILLED")
        self.assertIsNone(row["gross_realized_pnl"])

    def test_partial_entry_excludes_gross_pnl(self):
        row=reconcile_claim(claim(),{"edge-paper-test-001":[bracket(
            entry_filled="1",status="partially_filled")]})
        self.assertEqual(row["state"],"PARTIAL_OR_UNCONFIRMED_ENTRY")
        self.assertIsNone(row["gross_realized_pnl"])

    def test_partial_exit_does_not_count_as_closed(self):
        leg=[{"id":"s1","side":"sell","symbol":"AAPL","filled_qty":"1",
              "filled_avg_price":"107","status":"partially_filled"}]
        row=reconcile_claim(claim(),{"edge-paper-test-001":[bracket(legs=leg)]})
        self.assertEqual(row["state"],"ENTRY_FILLED_EXIT_INCOMPLETE")
        self.assertIsNone(row["gross_realized_pnl"])

    def test_missing_broker_order_requires_review(self):
        row=reconcile_claim(claim(),{})
        self.assertEqual(row["state"],"REVIEW_REQUIRED")
        self.assertEqual(row["reason"],"broker_order_not_in_recent_window")

    def test_uncertain_claim_is_never_assumed_filled(self):
        row=reconcile_claim(claim(status="UNCERTAIN"),
                            {"edge-paper-test-001":[bracket()]})
        self.assertEqual(row["state"],"REVIEW_REQUIRED")
        self.assertIsNone(row["gross_realized_pnl"])

    def test_broker_id_or_symbol_mismatch_requires_review(self):
        broker=bracket()
        for changed in (claim(broker_id="different"),claim(symbol="MSFT")):
            row=reconcile_claim(changed,{"edge-paper-test-001":[broker]})
            self.assertEqual(row["state"],"REVIEW_REQUIRED")

    def test_duplicate_orders_and_bad_leg_payloads_excluded(self):
        duplicate=reconcile_claim(claim(),{"edge-paper-test-001":[bracket(),bracket()]})
        self.assertEqual(duplicate["state"],"REVIEW_REQUIRED")
        for legs in (
            [{"id":"s1","symbol":"AAPL","side":"sell","filled_qty":"2",
              "filled_avg_price":None}],
            [{"id":"s1","symbol":"AAPL","side":"sell","filled_qty":"3",
              "filled_avg_price":"107"}],
            [{"id":"s1","symbol":"AAPL","side":"sell","filled_qty":"2",
              "filled_avg_price":"107"},
             {"id":"s1","symbol":"AAPL","side":"sell","filled_qty":"0"}],
        ):
            row=reconcile_claim(claim(),{"edge-paper-test-001":[bracket(legs=legs)]})
            self.assertEqual(row["state"],"REVIEW_REQUIRED")
            self.assertIsNone(row["gross_realized_pnl"])

    def test_no_matching_claims_does_not_count_external_orders(self):
        result=reconcile_recent_paper_trades(
            claims_reader=lambda:[],
            orders_reader=lambda **kw:[bracket()])
        self.assertEqual(result["closed_trade_count"],0)
        self.assertEqual(result["matched_gross_pnl"],0)
        self.assertFalse(result["complete_account_history"])

    def test_broker_reader_failure_raises_without_submitting(self):
        def broken(**kwargs): raise RuntimeError("paper broker down")
        with self.assertRaises(RuntimeError):
            reconcile_recent_paper_trades(claims_reader=lambda:[claim()],
                                          orders_reader=broken)

    def test_broker_reader_uses_only_all_orders_and_500_cap(self):
        called={}
        def orders_reader(**kwargs):
            called.update(kwargs)
            return []
        reconcile_recent_paper_trades(claims_reader=lambda:[],
                                      orders_reader=orders_reader)
        self.assertEqual(called,{"status":"all","limit":500})


class _Cursor:
    def __init__(self, data): self.data=data
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def execute(self,sql,params): self.data["sql"]=sql;self.data["params"]=params
    def fetchall(self): return self.data["rows"]

class _DB:
    def __init__(self,data): self.data=data
    def __enter__(self): return self
    def __exit__(self,*args): return False
    def cursor(self): return _Cursor(self.data)

class ClaimsReaderTests(unittest.TestCase):
    def test_recent_claims_is_bounded_read_only(self):
        data={"rows":[claim()]}
        rows=recent_order_claims(lambda:_DB(data),limit=999)
        self.assertEqual(rows[0]["symbol"],"AAPL")
        self.assertTrue(data["sql"].strip().startswith("SELECT"))
        self.assertEqual(data["params"],(100,))


if __name__=="__main__":
    unittest.main()
