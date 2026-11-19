import unittest
from unittest.mock import patch
from alpaca_paper_broker import PAPER_BASE, paper_bracket_payload, submit_paper_bracket, paper_account


class MockResponse:
    def raise_for_status(self): pass
    def json(self): return {"id": "paper-order"}


class MockClient:
    def __init__(self): self.calls=[]
    def post(self,url,**kwargs): self.calls.append(("POST",url,kwargs));return MockResponse()
    def get(self,url,**kwargs): self.calls.append(("GET",url,kwargs));return MockResponse()


class PaperBrokerTests(unittest.TestCase):
    def test_paper_endpoint_only(self):
        self.assertEqual(PAPER_BASE, "https://paper-api.alpaca.markets")
        self.assertNotIn("api.alpaca.markets/v2/orders", PAPER_BASE)

    def test_bracket_payload(self):
        d=paper_bracket_payload(symbol="SPY",quantity=2,entry_limit=100,stop_price=98,target_price=104,client_order_id="edge-paper-abc123")
        self.assertEqual(d["order_class"],"bracket")
        self.assertEqual(d["take_profit"]["limit_price"],"104")
        self.assertEqual(d["stop_loss"]["stop_price"],"98")

    def test_invalid_bracket_rejected(self):
        with self.assertRaises(ValueError):
            paper_bracket_payload(symbol="SPY",quantity=2,entry_limit=100,stop_price=101,target_price=104,client_order_id="edge-paper-abc123")

    @patch("alpaca_paper_broker.paper_credentials",return_value={"APCA-API-KEY-ID":"test","APCA-API-SECRET-KEY":"test"})
    def test_submission_never_uses_live_endpoint(self,_):
        client=MockClient()
        d=paper_bracket_payload(symbol="SPY",quantity=2,entry_limit=100,stop_price=98,target_price=104,client_order_id="edge-paper-abc123")
        submit_paper_bracket(d,client=client)
        self.assertEqual(client.calls[0][1],PAPER_BASE+"/v2/orders")
        self.assertEqual(client.calls[0][2]["json"]["order_class"],"bracket")

    @patch("alpaca_paper_broker.paper_credentials",return_value={"APCA-API-KEY-ID":"test","APCA-API-SECRET-KEY":"test"})
    def test_account_reads_paper_only(self,_):
        client=MockClient()
        paper_account(client=client)
        self.assertEqual(client.calls[0][1],PAPER_BASE+"/v2/account")


if __name__=="__main__":
    unittest.main()
