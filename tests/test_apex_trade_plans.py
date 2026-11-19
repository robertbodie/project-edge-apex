import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from apex_trade_plans import build_trade_plans


NOW = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)
FLAGS = {
    "EDGE_PAPER_AUTOPILOT_ENABLED": "true",
    "EDGE_PAPER_EXECUTION_ENABLED": "true",
    "EDGE_EXPERIMENTAL_STRATEGY_AUTHORIZED": "true",
    "EDGE_PAPER_NO_TRANSFERS": "true",
}
SIGNAL = {
    "symbol": "AAPL",
    "confirmed": True,
    "status": "BREAKOUT_CANDIDATE",
    "signal_bar": "2026-11-18T00:00:00+00:00",
    "entry": 100.0,
    "stop": 98.0,
    "target": 104.0,
}
QUOTE = {
    **SIGNAL,
    "entry": 100.2,
    "stop": 98.2,
    "target": 104.2,
    "reference_trade_time": "2026-11-19T15:59:35+00:00",
}


def broker(*, market_open=True, positions=None, orders=None):
    return {
        "mode": "ALPACA_PAPER",
        "account": {
            "status": "ACTIVE", "trading_blocked": False,
            "equity": "100000", "last_equity": "100000",
            "buying_power": "400000",
        },
        "positions": [] if positions is None else positions,
        "open_orders": [] if orders is None else orders,
        "clock": {"is_open": market_open},
    }


async def scanner(*, now):
    return {"scan_time": now.isoformat(),
            "candidates": [dict(SIGNAL), {
                "symbol": "SPY", "status": "NO_BREAKOUT",
                "confirmed": False,
            }]}


class TradePlanTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_candidate_produces_indicative_levels_not_orders(self):
        with patch.dict(os.environ, FLAGS, clear=True):
            result = await build_trade_plans(
                now=NOW, scanner=scanner, snapshot_reader=broker,
                quote_reader=lambda signal, **kwargs: dict(QUOTE),
            )
        self.assertEqual(result["mode"], "READ_ONLY_PAPER_PLAN_PREVIEW")
        self.assertEqual(result["orders_submitted"], 0)
        self.assertFalse(result["strategy_validated"])
        self.assertEqual(result["confirmed_count"], 1)
        self.assertEqual(result["scanned_count"], 2)
        plan = result["plans"][0]
        self.assertEqual(plan["decision"], "PASSES_INDICATIVE_PREVIEW")
        self.assertEqual(plan["proposed_entry"], 100.2)
        self.assertEqual(plan["proposed_stop"], 98.2)
        self.assertEqual(plan["proposed_target"], 104.2)
        self.assertGreater(plan["estimated_quantity"], 0)
        self.assertGreater(plan["estimated_risk_usd"], 0)
        self.assertNotIn("broker_order_id", plan)

    async def test_stale_quote_blocks_and_does_not_invent_levels(self):
        with patch.dict(os.environ, FLAGS, clear=True):
            result = await build_trade_plans(
                now=NOW, scanner=scanner, snapshot_reader=broker,
                quote_reader=lambda signal, **kwargs: None,
            )
        plan = result["plans"][0]
        self.assertEqual(plan["decision"], "BLOCKED")
        self.assertIn("fresh_iex_reference_unavailable_or_stale", plan["reasons"])
        self.assertIsNone(plan["proposed_entry"])
        self.assertIsNone(plan["estimated_quantity"])
        self.assertEqual(plan["signal_entry"], 100.0)

    async def test_existing_exposure_rejected(self):
        with patch.dict(os.environ, FLAGS, clear=True):
            result = await build_trade_plans(
                now=NOW, scanner=scanner,
                snapshot_reader=lambda: broker(positions=[{"symbol": "AAPL"}]),
                quote_reader=lambda signal, **kwargs: dict(QUOTE),
            )
        self.assertIn("duplicate_symbol_exposure", result["plans"][0]["reasons"])

    async def test_market_closed_blocks(self):
        with patch.dict(os.environ, FLAGS, clear=True):
            result = await build_trade_plans(
                now=NOW, scanner=scanner,
                snapshot_reader=lambda: broker(market_open=False),
                quote_reader=lambda signal, **kwargs: dict(QUOTE),
            )
        self.assertIn("paper_market_closed", result["plans"][0]["reasons"])

    async def test_disabled_flags_block_indicative_plan(self):
        with patch.dict(os.environ, {}, clear=True):
            result = await build_trade_plans(
                now=NOW, scanner=scanner, snapshot_reader=broker,
                quote_reader=lambda signal, **kwargs: dict(QUOTE),
            )
        self.assertIn("experimental_paper_execution_disabled", result["plans"][0]["reasons"])
        self.assertIn("no_transfer_declaration_missing", result["plans"][0]["reasons"])

    async def test_no_confirmed_signals_requires_no_broker_or_quote(self):
        async def no_signal(*, now):
            return {"scan_time": now.isoformat(),
                    "candidates": [{"symbol": "TSLA", "status": "NO_BREAKOUT",
                                    "confirmed": False}]}
        def unavailable():
            raise AssertionError("Broker should not be called with no signal")
        with patch.dict(os.environ, FLAGS, clear=True):
            result = await build_trade_plans(
                now=NOW, scanner=no_signal, snapshot_reader=unavailable,
                quote_reader=lambda *a, **kw: unavailable(),
            )
        self.assertEqual(result["confirmed_count"], 0)
        self.assertEqual(result["plans"], [])
        self.assertEqual(result["orders_submitted"], 0)

    async def test_broker_unavailable_fails_closed(self):
        def unavailable():
            raise RuntimeError("Provider offline")
        with patch.dict(os.environ, FLAGS, clear=True):
            result = await build_trade_plans(
                now=NOW, scanner=scanner, snapshot_reader=unavailable,
                quote_reader=lambda signal, **kwargs: dict(QUOTE),
            )
        self.assertEqual(result["plans"][0]["decision"], "BLOCKED")
        self.assertIn("broker_snapshot_unavailable", result["plans"][0]["reasons"])


if __name__ == "__main__":
    unittest.main()
