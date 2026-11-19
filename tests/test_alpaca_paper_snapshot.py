import unittest
from unittest.mock import patch
from alpaca_paper_broker import PAPER_BASE, paper_positions, paper_orders, paper_clock, paper_broker_snapshot


class FakeResponse:
    def __init__(self,data): self.data=data
    def raise_for_status(self): pass
    def json(self): return self.data


class FakeClient:
    def __init__(self): self.calls=[]
    def get(self,url,**kwargs):
        self.calls.append((url,kwargs))
        if url.endswith("/account"): return FakeResponse({"equity":"10000","buying_power":"5000"})
        if url.endswith("/positions"): return FakeResponse([{"symbol":"SPY","qty":"2"}])
        if url.endswith("/orders"): return FakeResponse([{"symbol":"SPY","status":"new"}])
        if url.endswith("/clock"): return FakeResponse({"is_open":True})
        raise AssertionError(url)


class PaperSnapshotTests(unittest.TestCase):
    @patch("alpaca_paper_broker.paper_credentials",return_value={"APCA-API-KEY-ID":"test","APCA-API-SECRET-KEY":"test"})
    def test_snapshot_reads_only_paper(self,_):
        client=FakeClient()
        snapshot=paper_broker_snapshot(client=client)
        self.assertFalse(snapshot["trading_enabled"])
        self.assertEqual(len(snapshot["positions"]),1)
        self.assertEqual(len(snapshot["open_orders"]),1)
        self.assertTrue(snapshot["clock"]["is_open"])
        self.assertEqual(len(client.calls),4)
        self.assertTrue(all(url.startswith(PAPER_BASE+"/v2/") for url,_ in client.calls))
        self.assertEqual(client.calls[2][1]["params"]["nested"],"true")

    @patch("alpaca_paper_broker.paper_credentials",return_value={})
    def test_invalid_order_status_rejected(self,_):
        with self.assertRaises(ValueError):
            paper_orders(client=FakeClient(),status="bogus")

    @patch("alpaca_paper_broker.paper_credentials",return_value={})
    def test_invalid_clock_rejected(self,_):
        class BadClock(FakeClient):
            def get(self,url,**kwargs): return FakeResponse({"is_open":"yes"})
        with self.assertRaises(ValueError):
            paper_clock(client=BadClock())


if __name__=="__main__":
    unittest.main()
