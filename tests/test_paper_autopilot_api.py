import unittest
from unittest.mock import patch
from paper_autopilot_api import run_autopilot_dry_run


class DryRunTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_order_submission(self):
        async def fake_cycle(**kwargs):
            self.assertIs(kwargs["execution"],False)
            return {"orders":[],"blocked_reasons":["execution_disabled"]}
        with patch("paper_autopilot_api.run_paper_cycle",side_effect=fake_cycle):
            result=await run_autopilot_dry_run()
        self.assertEqual(result["paper_orders_submitted"],0)
        self.assertEqual(result["run_mode"],"DRY_RUN")

    async def test_provider_error_is_sanitized(self):
        async def broken(**kwargs):
            raise RuntimeError("sensitive broker message")
        from fastapi import HTTPException
        with patch("paper_autopilot_api.run_paper_cycle",side_effect=broken):
            with self.assertRaises(HTTPException) as raised:
                await run_autopilot_dry_run()
        self.assertNotIn("sensitive",raised.exception.detail)


if __name__=="__main__":
    unittest.main()
