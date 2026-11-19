import os
import unittest
from datetime import datetime,timezone
from unittest.mock import patch
from paper_experimental_tick import experimental_paper_tick


class ExperimentalTickTests(unittest.IsolatedAsyncioTestCase):
    async def test_off_by_default(self):
        with patch.dict(os.environ,{},clear=True):
            result=await experimental_paper_tick(connection_factory=lambda:None)
        self.assertEqual(result["status"],"DISABLED")

    async def test_no_transfer_attestation_blocks(self):
        flags={"EDGE_PAPER_AUTOPILOT_ENABLED":"true",
               "EDGE_PAPER_EXECUTION_ENABLED":"true",
               "EDGE_EXPERIMENTAL_STRATEGY_AUTHORIZED":"true"}
        with patch.dict(os.environ,flags,clear=True):
            result=await experimental_paper_tick(connection_factory=lambda:None)
        self.assertEqual(result["status"],"BLOCKED_NO_TRANSFER_ATTESTATION")

    async def test_market_closed_blocks(self):
        flags={key:"true" for key in ("EDGE_PAPER_AUTOPILOT_ENABLED",
             "EDGE_PAPER_EXECUTION_ENABLED","EDGE_EXPERIMENTAL_STRATEGY_AUTHORIZED",
             "EDGE_PAPER_NO_TRANSFERS")}
        snapshot=lambda:{"mode":"ALPACA_PAPER",
             "account":{"status":"ACTIVE","trading_blocked":False,
                        "equity":"10000","last_equity":"10000"},
             "clock":{"is_open":False}}
        with patch.dict(os.environ,flags,clear=True):
            result=await experimental_paper_tick(connection_factory=lambda:None,
                snapshot_reader=snapshot,
                now=datetime(2026,11,19,16,0,tzinfo=timezone.utc))
        self.assertEqual(result["status"],"MARKET_CLOSED")


if __name__=="__main__":
    unittest.main()
