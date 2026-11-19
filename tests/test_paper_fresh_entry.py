import datetime as dt
import os
import unittest
from unittest.mock import patch
from paper_fresh_entry import fresh_entry


class Response:
    def __init__(self, price, timestamp):
        self.price=price
        self.timestamp=timestamp
    def raise_for_status(self):
        pass
    def json(self):
        return {"trade":{"p":self.price,"t":self.timestamp}}


class Client:
    def __init__(self, price, timestamp):
        self.price=price
        self.timestamp=timestamp
    def get(self,*args,**kwargs):
        return Response(self.price,self.timestamp)


class FreshQuoteTests(unittest.TestCase):
    def setUp(self):
        self.now=dt.datetime(2026,11,19,16,tzinfo=dt.timezone.utc)
        self.signal={"symbol":"AAPL","entry":100.0,"stop":98.0,"target":104.0}
    def test_fresh_quote_reprices_bracket(self):
        with patch.dict(os.environ,{"APCA_API_KEY_ID":"test","APCA_API_SECRET_KEY":"test"}):
            out=fresh_entry(self.signal,now=self.now,client=Client(100.5,"2026-11-19T15:59:30Z"))
        self.assertEqual(out["entry"],100.7)
        self.assertLess(out["stop"],out["entry"])
        self.assertGreater(out["target"],out["entry"])
    def test_stale_quote_rejected(self):
        with patch.dict(os.environ,{"APCA_API_KEY_ID":"test","APCA_API_SECRET_KEY":"test"}):
            out=fresh_entry(self.signal,now=self.now,client=Client(100.5,"2026-11-19T15:50:00Z"))
        self.assertIsNone(out)
    def test_price_jump_rejected(self):
        with patch.dict(os.environ,{"APCA_API_KEY_ID":"test","APCA_API_SECRET_KEY":"test"}):
            out=fresh_entry(self.signal,now=self.now,client=Client(106,"2026-11-19T15:59:30Z"))
        self.assertIsNone(out)


if __name__=="__main__":
    unittest.main()
