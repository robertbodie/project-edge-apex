import unittest
from unittest.mock import patch
from paper_autopilot_controller import PaperProposal
from paper_execution import ExecutionResult
from paper_order_claims import OrderClaim
from paper_submission_service import submit_claimed_paper_order


class SubmissionServiceTests(unittest.TestCase):
    def setUp(self):
        self.proposal=PaperProposal(True,(),{"client_order_id":"edge-paper-abc","symbol":"SPY"})

    @patch("paper_submission_service.claim_paper_order")
    def test_disabled_does_not_claim(self,claim):
        with self.assertRaises(PermissionError):
            submit_claimed_paper_order(connection=object(),proposal=self.proposal)
        claim.assert_not_called()

    @patch("paper_submission_service.reconcile_and_submit")
    @patch("paper_submission_service.claim_paper_order",return_value=OrderClaim(False,"edge-paper-abc","UNCERTAIN"))
    def test_duplicate_does_not_post(self,claim,submit):
        result=submit_claimed_paper_order(connection=object(),proposal=self.proposal,execution_enabled=True)
        self.assertEqual(result.status,"DUPLICATE_CLAIM_UNCERTAIN")
        submit.assert_not_called()

    @patch("paper_submission_service.record_paper_order_outcome")
    @patch("paper_submission_service.reconcile_and_submit",return_value=ExecutionResult("SUBMITTED_PAPER","edge-paper-abc","alpaca-123"))
    @patch("paper_submission_service.claim_paper_order",return_value=OrderClaim(True,"edge-paper-abc","CLAIMED"))
    def test_success_recorded(self,claim,submit,record):
        result=submit_claimed_paper_order(connection=object(),proposal=self.proposal,execution_enabled=True)
        self.assertEqual(result.broker_order_id,"alpaca-123")
        self.assertEqual(record.call_args.kwargs["status"],"SUBMITTED")

    @patch("paper_submission_service.record_paper_order_outcome")
    @patch("paper_submission_service.reconcile_and_submit",side_effect=TimeoutError("unknown broker outcome"))
    @patch("paper_submission_service.claim_paper_order",return_value=OrderClaim(True,"edge-paper-abc","CLAIMED"))
    def test_timeout_marks_uncertain_and_does_not_retry(self,claim,submit,record):
        with self.assertRaises(TimeoutError):
            submit_claimed_paper_order(connection=object(),proposal=self.proposal,execution_enabled=True)
        submit.assert_called_once()
        self.assertEqual(record.call_args.kwargs["status"],"UNCERTAIN")


if __name__=="__main__":
    unittest.main()
