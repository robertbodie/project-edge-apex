"""Offline, deterministic checks for the persistent paper-only decision ledger."""
import json
import unittest
from datetime import datetime, timezone
from uuid import uuid4
from paper_decision_ledger import (
    create_decision_tables, start_decision_run, record_decision,
    finish_decision_run, recent_decisions,
)


class _Cursor:
    def __init__(self, owner):
        self.owner = owner
    def __enter__(self):
        return self
    def __exit__(self, *_):
        return False
    def execute(self, sql, params=None):
        self.owner.calls.append((sql, params))
    def fetchone(self):
        return self.owner.latest
    def fetchall(self):
        return self.owner.rows


class _Connection:
    def __init__(self, owner):
        self.owner = owner
    def __enter__(self):
        return self
    def __exit__(self, *_):
        return False
    def cursor(self):
        return _Cursor(self.owner)


class FakeDB:
    def __init__(self):
        self.calls = []
        self.latest = None
        self.rows = []
    def __call__(self):
        return _Connection(self)


class PaperDecisionLedgerTests(unittest.TestCase):
    def test_schema_creates_durable_run_and_event_tables(self):
        db = FakeDB()
        create_decision_tables(_Cursor(db))
        sql = " ".join(x[0] for x in db.calls)
        self.assertIn("paper_decision_runs", sql)
        self.assertIn("paper_decision_events", sql)
        self.assertIn("REFERENCES paper_decision_runs", sql)

    def test_event_persists_only_source_status_and_reasons(self):
        db = FakeDB()
        run = uuid4()
        start_decision_run(db, run)
        record_decision(db, run, {
            "symbol": "AAPL",
            "status": "BLOCKED_CONTEXT",
            "reasons": ["news_coverage_unavailable"],
            "context": {
                "ranking_points": 2,
                "raw_headline": "SHOULD NOT PERSIST",
                "source_status": {"news": "unavailable",
                                  "fundamentals": "reported", "insider": "none"},
            },
        })
        sql, params = db.calls[-1]
        self.assertIn("INSERT INTO paper_decision_events", sql)
        self.assertEqual(params[1:3], ("AAPL", "BLOCKED_CONTEXT"))
        self.assertEqual(json.loads(params[3]), ["news_coverage_unavailable"])
        self.assertEqual(json.loads(params[4])["news"], "unavailable")
        self.assertNotIn("SHOULD NOT PERSIST", repr(params))

    def test_complete_run_stores_counts_and_status(self):
        db = FakeDB()
        run = uuid4()
        finish_decision_run(db, run, {
            "status": "EXPERIMENTAL_PAPER",
            "scanned_count": 7,
            "confirmed_count": 1,
        })
        self.assertEqual(db.calls[0][1][:4],
                         ("COMPLETED", "EXPERIMENTAL_PAPER", 7, 1))

    def test_invalid_symbol_rejected_without_storage(self):
        db = FakeDB()
        with self.assertRaises(ValueError):
            record_decision(db, uuid4(), {
                "symbol": "AAPL; DROP TABLE paper_decision_events",
                "status": "BLOCKED",
            })
        self.assertEqual(db.calls, [])

    def test_recent_history_is_read_only_bounded_and_serialized(self):
        db = FakeDB()
        now = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)
        run = uuid4()
        db.latest = {"run_id": run, "started_at": now,
                     "status": "COMPLETED"}
        db.rows = [{"run_id": run, "recorded_at": now, "symbol": "MSFT",
                    "status": "BLOCKED", "reasons": ["risk_cap"]}]
        result = recent_decisions(db, limit=9999)
        self.assertTrue(result["paper_only"])
        self.assertEqual(result["latest_run"]["run_id"], str(run))
        self.assertEqual(result["decisions"][0]["symbol"], "MSFT")
        self.assertEqual(db.calls[1][1], (100,))
        self.assertTrue(all(sql.strip().startswith("SELECT")
                            for sql, _ in db.calls))


if __name__ == "__main__":
    unittest.main()
