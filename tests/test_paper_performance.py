"""Offline regression tests for immutable Alpaca PAPER gross performance journal."""
import unittest
from contextlib import nullcontext
from decimal import Decimal
from unittest.mock import patch

from paper_performance import (
    _verified_fields, capture_verified_brackets, create_verified_journal_table,
    read_verified_performance,
)


def completed_trade(*, gross=10.0, client_id="edge-paper-123"):
    return {"state":"CLOSED_GROSS_MATCHED",
            "client_order_id":client_id,"symbol":"AAPL",
            "broker_order_id":"paper-123",
            "entry_filled_qty":2.0,"exit_filled_qty":2.0,
            "entry_avg_price":100.0,"exit_avg_price":105.0,
            "gross_realized_pnl":gross}


class Database:
    def __init__(self):
        self.calls=[]
        self.records={}
        self.current=None
        self.record_key=None
        self.summary=None
        self.recent=[]
    def __call__(self):return self
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def transaction(self):return nullcontext()
    def cursor(self):return self
    def execute(self,sql,params=None):
        self.calls.append((sql,params))
        if "INSERT INTO paper_verified_bracket_journal" in sql:
            client_id=params[0]
            self.record_key=client_id
            if client_id not in self.records:
                names=("symbol","broker_order_id","entry_filled_qty",
                       "exit_filled_qty","entry_avg_price",
                       "exit_avg_price","gross_realized_pnl")
                self.records[client_id]=dict(zip(names,params[1:]))
                self.current={"client_order_id":client_id}
            else:
                self.current=None
        elif "SELECT symbol,broker_order_id" in sql:
            self.current=self.records.get(params[0])
        elif "COUNT(*) AS closed_count" in sql:
            self.current=self.summary
    def fetchone(self):return self.current
    def fetchall(self):return self.recent


class PerformanceTests(unittest.TestCase):
    def test_schema_creates_separate_verified_table(self):
        db=Database()
        create_verified_journal_table(db)
        sql=" ".join(stmt for stmt,_ in db.calls)
        self.assertIn("paper_verified_bracket_journal",sql)
        self.assertIn("client_order_id TEXT PRIMARY KEY",sql)

    def test_first_capture_and_idempotent_repeat(self):
        db=Database()
        with patch("paper_performance.reconcile_recent_paper_trades",
                   return_value={"trades":[completed_trade()],
                                 "unverified_count":1}) as reconciler:
            result=capture_verified_brackets(connection_factory=db)
            again=capture_verified_brackets(connection_factory=db)
        self.assertEqual(result["captured_new"],1)
        self.assertEqual(result["needs_review"],1)
        self.assertEqual(again["captured_new"],0)
        self.assertEqual(again["already_captured"],1)
        self.assertEqual(len(db.records),1)
        self.assertFalse(result["execution_enabled"])
        self.assertTrue(reconciler.called)

    def test_past_fill_repricing_detects_conflict_instead_of_rewrite(self):
        db=Database()
        with patch("paper_performance.reconcile_recent_paper_trades",
                   return_value={"trades":[completed_trade()],
                                 "unverified_count":0}):
            capture_verified_brackets(connection_factory=db)
        shifted={**completed_trade(),"entry_avg_price":101.0,
                 "gross_realized_pnl":8.0}
        with patch("paper_performance.reconcile_recent_paper_trades",
                   return_value={"trades":[shifted],
                                 "unverified_count":0}):
            with self.assertRaisesRegex(RuntimeError,"conflicts"):
                capture_verified_brackets(connection_factory=db)
        self.assertEqual(db.records["edge-paper-123"]["entry_avg_price"],
                         Decimal("100.0"))

    def test_unconfirmed_order_never_written(self):
        db=Database()
        with patch("paper_performance.reconcile_recent_paper_trades",
                   return_value={"trades":[{"state":"REVIEW_REQUIRED",
                                     "client_order_id":"edge-paper-456"}],
                                 "unverified_count":1}):
            result=capture_verified_brackets(connection_factory=db)
        self.assertEqual(result["captured_new"],0)
        self.assertEqual(db.records,{})
        self.assertFalse(any("INSERT INTO paper_verified" in sql
                             for sql,_ in db.calls))

    def test_invalid_value_prevents_capture(self):
        bad={**completed_trade(),"gross_realized_pnl":999}
        with self.assertRaisesRegex(ValueError,"Inconsistent"):
            _verified_fields(bad)
        bad={**completed_trade(),"entry_avg_price":float("nan")}
        with self.assertRaises(ValueError):
            _verified_fields(bad)

    def test_gross_performance_from_persisted_journal(self):
        db=Database()
        db.summary={
            "closed_count":4,
            "total_gross":Decimal("12.50"),
            "wins":2,"losses":1,"breakeven":1,
            "gross_winning_total":Decimal("20.50"),
            "gross_losing_total":Decimal("-8.00"),
            "first_observed":None,"last_observed":None,
        }
        db.recent=[{"client_order_id":"edge-paper-123",
                    "symbol":"AAPL","broker_order_id":"paper-123",
                    "entry_filled_qty":Decimal("2"),
                    "exit_filled_qty":Decimal("2"),
                    "entry_avg_price":Decimal("100"),
                    "exit_avg_price":Decimal("105"),
                    "gross_realized_pnl":Decimal("10"),
                    "first_observed_at":None,
                    "strategy_key":None,"source":"ALPACA_PAPER_BRACKET"}]
        report=read_verified_performance(db)
        self.assertEqual(report["total_gross_pnl"],12.5)
        self.assertEqual(report["descriptive_gross_win_rate_pct"],50)
        self.assertEqual(report["gross_profit_factor"],2.563)
        self.assertEqual(report["verified_closed_count"],4)
        self.assertIsNone(report["recent_trades"][0]["strategy_key"])
        self.assertFalse(report["strategy_attribution_available"])
        self.assertFalse(report["net_pnl_available"])
        self.assertFalse(report["risk_adjusted_metrics_available"])
        self.assertFalse(report["enough_trades_for_preliminary_review"])
        self.assertTrue(all(sql.strip().startswith("SELECT") for sql,_ in db.calls))

    def test_empty_journal_shows_unknown_not_zero_profit(self):
        db=Database()
        db.summary={"closed_count":0,"total_gross":Decimal("0"),
                    "wins":0,"losses":0,"breakeven":0,
                    "gross_winning_total":Decimal("0"),
                    "gross_losing_total":Decimal("0"),
                    "first_observed":None,"last_observed":None}
        report=read_verified_performance(db)
        self.assertIsNone(report["total_gross_pnl"])
        self.assertIsNone(report["descriptive_gross_win_rate_pct"])
        self.assertIsNone(report["gross_profit_factor"])
        self.assertIn("No broker-matched",report["assessment"])


if __name__=="__main__":
    unittest.main()
