import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import app


class PaperStatusTests(unittest.TestCase):
    @patch("app.paper_broker_snapshot")
    def test_status_reports_broker_state_without_secrets(self,snapshot):
        snapshot.return_value={"account":{"equity":"10000","buying_power":"8000","status":"ACTIVE"},
            "positions":[{"symbol":"SPY","qty":"2","unrealized_pl":"10"}],
            "open_orders":[{"id":"abc","client_order_id":"edge-paper-abc","symbol":"QQQ","status":"new"}],
            "clock":{"is_open":True}}
        with patch.dict("os.environ",{"EDGE_APPROVAL_TOKEN":"test-secret"}):
            with TestClient(app) as client:
                response=client.get("/api/paper-autopilot/status",headers={"X-EDGE-TOKEN":"test-secret"})
        self.assertEqual(response.status_code,200)
        data=response.json()
        self.assertFalse(data["automatic_order_submission_enabled"])
        self.assertEqual(data["paper_positions"][0]["symbol"],"SPY")
        self.assertNotIn("test-secret",str(data))

    def test_requires_auth(self):
        with patch.dict("os.environ",{"EDGE_APPROVAL_TOKEN":"test-secret"}):
            with TestClient(app) as client:
                response=client.get("/api/paper-autopilot/status")
        self.assertEqual(response.status_code,401)


if __name__=="__main__":
    unittest.main()
