import unittest
from unittest.mock import patch
from paper_autopilot_controller import PaperProposal
from paper_execution import reconcile_and_submit


class PaperExecutionTests(unittest.TestCase):
    def setUp(self):
        self.proposal=PaperProposal(True,(),{"client_order_id":"edge-paper-abc","order_class":"bracket","side":"buy"})

    def test_disabled_by_default(self):
        with self.assertRaises(PermissionError):
            reconcile_and_submit(proposal=self.proposal)

    def test_unapproved_never_submits(self):
        with self.assertRaises(ValueError):
            reconcile_and_submit(proposal=PaperProposal(False,("no",),None),execution_enabled=True)

    @patch("paper_execution.submit_paper_bracket")
    @patch("paper_execution.paper_orders")
    def test_duplicate_detected_in_closed_history(self,orders,submit):
        orders.return_value=[{"client_order_id":"edge-paper-abc","id":"old","status":"filled"}]
        result=reconcile_and_submit(proposal=self.proposal,execution_enabled=True)
        self.assertEqual(result.status,"ALREADY_SUBMITTED")
        orders.assert_called_once_with(client=None,status="all",limit=500)
        submit.assert_not_called()

    @patch("paper_execution.submit_paper_bracket",return_value={"id":"new"})
    @patch("paper_execution.paper_orders",return_value=[])
    def test_new_paper_order_submitted(self,orders,submit):
        result=reconcile_and_submit(proposal=self.proposal,execution_enabled=True)
        self.assertEqual(result.status,"SUBMITTED_PAPER")
        submit.assert_called_once()

    @patch("paper_execution.submit_paper_bracket")
    @patch("paper_execution.paper_orders",return_value=[{"id":"broken"}])
    def test_malformed_history_fails_closed(self,orders,submit):
        with self.assertRaises(ValueError):
            reconcile_and_submit(proposal=self.proposal,execution_enabled=True)
        submit.assert_not_called()


if __name__=="__main__":
    unittest.main()
