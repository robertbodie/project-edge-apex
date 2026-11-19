import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from paper_experimental_tick import experimental_paper_tick


NOW = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)
FLAGS = {
    "EDGE_PAPER_AUTOPILOT_ENABLED": "true",
    "EDGE_PAPER_EXECUTION_ENABLED": "true",
    "EDGE_EXPERIMENTAL_STRATEGY_AUTHORIZED": "true",
    "EDGE_PAPER_NO_TRANSFERS": "true",
}


def broker():
    return {"mode": "ALPACA_PAPER",
            "account": {"status": "ACTIVE", "trading_blocked": False,
                        "equity": "100000", "last_equity": "100000"},
            "positions": [], "open_orders": [],
            "clock": {"is_open": True}}


async def scan():
    return {"candidates": [
        {"symbol": "AAPL", "confirmed": True, "signal_bar": "2026-11-18",
         "entry": 100.0, "stop": 97.0, "target": 106.0},
        {"symbol": "MSFT", "confirmed": True, "signal_bar": "2026-11-18",
         "entry": 200.0, "stop": 195.0, "target": 210.0},
    ]}


class _Connection:
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False


class MultiFactorTickTests(unittest.IsolatedAsyncioTestCase):
    async def test_bad_news_vetoes_candidate_before_order(self):
        async def context(symbol, **kwargs):
            if symbol == "AAPL":
                return {"symbol": symbol, "eligible": False,
                        "ranking_points": 0,
                        "block_reasons": ["unverified_major_news_event_requires_review"],
                        "source_status": {"news": "headlines_found"}}
            return {"symbol": symbol, "eligible": True,
                    "ranking_points": 2, "block_reasons": [],
                    "source_status": {"news": "no_recent_headlines",
                                      "fundamentals": "reported"}}

        proposals = []
        def proposer(**kwargs):
            proposals.append(kwargs["signal"]["symbol"])
            return SimpleNamespace(approved=False,
                                   reasons=("test_stop",), order=None)

        with patch.dict(os.environ, FLAGS, clear=True), patch(
            "paper_experimental_tick.fresh_entry", side_effect=lambda s, **kw: s
        ), patch("paper_experimental_tick.propose_paper_order", side_effect=proposer):
            result = await experimental_paper_tick(
                connection_factory=_Connection, scanner=scan,
                snapshot_reader=broker, context_retriever=context,
                now=NOW)
        self.assertEqual(proposals, ["MSFT"])
        blocked = {x["symbol"]: x for x in result["orders"]}
        self.assertEqual(blocked["AAPL"]["status"], "BLOCKED_CONTEXT")
        self.assertEqual(blocked["MSFT"]["status"], "BLOCKED")
        self.assertEqual(blocked["MSFT"]["context"]["ranking_points"], 2)

    async def test_ranked_evidence_order_drives_candidate_priority(self):
        async def context(symbol, **kwargs):
            return {"symbol": symbol, "eligible": True,
                    "ranking_points": 3 if symbol == "MSFT" else 1,
                    "block_reasons": [], "source_status": {}}

        attempts = []
        def proposer(**kwargs):
            attempts.append(kwargs["signal"]["symbol"])
            return SimpleNamespace(approved=False,
                                   reasons=("mock_block",), order=None)

        with patch.dict(os.environ, FLAGS, clear=True), patch(
            "paper_experimental_tick.fresh_entry", side_effect=lambda s, **kw: s
        ), patch("paper_experimental_tick.propose_paper_order", side_effect=proposer):
            await experimental_paper_tick(
                connection_factory=_Connection, scanner=scan,
                snapshot_reader=broker, context_retriever=context,
                now=NOW)
        self.assertEqual(attempts, ["MSFT", "AAPL"])

    async def test_context_provider_failure_prevents_order(self):
        async def broken(symbol, **kwargs):
            raise RuntimeError("provider offline")

        with patch.dict(os.environ, FLAGS, clear=True):
            result = await experimental_paper_tick(
                connection_factory=_Connection, scanner=scan,
                snapshot_reader=broker, context_retriever=broken,
                now=NOW)
        self.assertEqual(len(result["orders"]), 2)
        self.assertTrue(all(x["status"] == "BLOCKED_CONTEXT"
                            for x in result["orders"]))
        self.assertEqual(result["orders"][0]["reasons"],
                         ["public_context_unavailable"])

    async def test_approved_trade_is_logged_before_broker_submission(self):
        async def context(symbol, **kwargs):
            return {"symbol": symbol, "eligible": True,
                    "ranking_points": 1, "block_reasons": [],
                    "source_status": {"news": "headlines_found"}}
        ordered = []
        def recorder(event):
            ordered.append("audit:" + event["status"])
        def sender(**kwargs):
            ordered.append("broker:send")
            return SimpleNamespace(status="SUBMITTED", broker_order_id="paper-123")
        def proposal(**kwargs):
            return SimpleNamespace(approved=True, reasons=(),
                                   order={"client_order_id": "edge-paper-test"})
        async def one_symbol():
            return {"candidates": [{"symbol": "AAPL", "confirmed": True,
                    "signal_bar": "2026-11-18", "entry": 100.0,
                    "stop": 97.0, "target": 106.0}]}
        with patch.dict(os.environ, FLAGS, clear=True), patch(
            "paper_experimental_tick.fresh_entry", side_effect=lambda s, **kw: s
        ), patch("paper_experimental_tick.propose_paper_order", side_effect=proposal):
            result = await experimental_paper_tick(
                connection_factory=_Connection, scanner=one_symbol,
                snapshot_reader=broker, context_retriever=context,
                submitter=sender, decision_recorder=recorder, now=NOW)
        self.assertEqual(ordered, [
            "audit:APPROVED_FOR_PAPER_SUBMISSION",
            "broker:send", "audit:SUBMITTED"])
        self.assertEqual(result["orders"][0]["broker_order_id"], "paper-123")

    async def test_audit_failure_prevents_broker_submission(self):
        async def context(symbol, **kwargs):
            return {"symbol": symbol, "eligible": True,
                    "ranking_points": 1, "block_reasons": [], "source_status": {}}
        sent = []
        async def one_symbol():
            return {"candidates": [{"symbol": "MSFT", "confirmed": True,
                    "signal_bar": "2026-11-18", "entry": 100.0,
                    "stop": 97.0, "target": 106.0}]}
        def recorder(event):
            if event["status"] == "APPROVED_FOR_PAPER_SUBMISSION":
                raise RuntimeError("audit storage failed")
        def sender(**kwargs):
            sent.append(True)
            return SimpleNamespace(status="SUBMITTED", broker_order_id="paper-123")
        with patch.dict(os.environ, FLAGS, clear=True), patch(
            "paper_experimental_tick.fresh_entry", side_effect=lambda s, **kw: s
        ), patch("paper_experimental_tick.propose_paper_order",
                 return_value=SimpleNamespace(approved=True, reasons=(), order={})):
            with self.assertRaisesRegex(RuntimeError, "audit storage failed"):
                await experimental_paper_tick(
                    connection_factory=_Connection, scanner=one_symbol,
                    snapshot_reader=broker, context_retriever=context,
                    submitter=sender, decision_recorder=recorder, now=NOW)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
