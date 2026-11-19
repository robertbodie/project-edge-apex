import os
import unittest
from unittest.mock import patch
from paper_autopilot_readiness import readiness_report


class ReadinessTests(unittest.TestCase):
    def test_defaults_fail_closed(self):
        result=readiness_report()
        self.assertFalse(result["ready_for_unattended_paper_execution"])
        self.assertEqual(len(result["blocking_items"]),6)

    def test_flag_alone_is_not_readiness(self):
        with patch.dict(os.environ,{"EDGE_PAPER_AUTOPILOT_ENABLED":"true"}):
            result=readiness_report()
        self.assertTrue(result["execution_flag_configured"])
        self.assertFalse(result["ready_for_unattended_paper_execution"])

    def test_complete_evidence(self):
        result=readiness_report(broker_access=True,cash_flows_verified=True,
            realized_pnl_verified=True,strategy_approved=True,
            scheduler_verified=True,end_to_end_paper_test=True)
        self.assertTrue(result["ready_for_unattended_paper_execution"])


if __name__=="__main__":
    unittest.main()
