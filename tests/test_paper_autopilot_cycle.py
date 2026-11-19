import os
import unittest
from unittest.mock import patch
from paper_autopilot_cycle import run_paper_cycle


async def scan():
    return {"candidates":[{"symbol":"SPY","confirmed":True,"signal_bar":"2026-11-18T00:00:00+00:00",
                           "entry":100,"stop":98,"target":104}]}


class CycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_default(self):
        with patch.dict(os.environ,{},clear=True):
            result=await run_paper_cycle(scanner=scan)
        self.assertIn("execution_disabled",result["blocked_reasons"])

    async def test_missing_trusted_providers(self):
        with patch.dict(os.environ,{"EDGE_PAPER_AUTOPILOT_ENABLED":"true"}):
            result=await run_paper_cycle(scanner=scan,execution=True)
        self.assertIn("trusted_risk_or_strategy_provider_missing",result["blocked_reasons"])

    async def test_unverified_cash_flows_block(self):
        broker=lambda:{"account":{"status":"ACTIVE","trading_blocked":False,
                "equity":"10000","last_equity":"10000"}}
        with patch.dict(os.environ,{"EDGE_PAPER_AUTOPILOT_ENABLED":"true"}):
            result=await run_paper_cycle(scanner=scan,execution=True,
                connection_factory=lambda:object(),snapshot_reader=broker,
                cash_flow_verification=lambda:{"verified":False},
                strategy_approval=lambda s:True)
        self.assertIn("cash_flows_unverified",result["blocked_reasons"])


if __name__=="__main__":
    unittest.main()
