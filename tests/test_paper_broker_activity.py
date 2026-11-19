import unittest
from paper_broker_activity import broker_activity


class BrokerActivityTests(unittest.TestCase):
    def test_returns_real_broker_orders_with_no_fake_realized_pnl(self):
        account=lambda: {"status":"ACTIVE","equity":"100100","last_equity":"100000","buying_power":"400000","cash":"10000"}
        positions=lambda: [{"symbol":"AAPL","unrealized_pl":"12.50"}]
        orders=lambda **kwargs: [{"id":"abc","client_order_id":"edge-paper-123","symbol":"AAPL","side":"buy",
                                  "qty":"2","filled_qty":"2","filled_avg_price":"200.00","status":"filled",
                                  "legs":[{"id":"def","type":"stop","status":"new"}]},
                                 {"id":"xyz","client_order_id":"manual-1","symbol":"SPY","side":"buy",
                                  "qty":"1","filled_qty":"0","status":"new"}]
        d=broker_activity(account_reader=account,positions_reader=positions,orders_reader=orders)
        self.assertEqual(d["source"],"ALPACA_BROKER")
        self.assertEqual(d["edge_order_count"],1)
        self.assertEqual(d["filled_order_count"],1)
        self.assertEqual(d["open_position_unrealized_pl"],12.5)
        self.assertEqual(d["orders"][0]["legs"][0]["status"],"new")
        self.assertNotIn("realized_pnl",d)
    def test_does_not_fabricate_missing_pnl(self):
        d=broker_activity(account_reader=lambda:{"equity":"100"},
                          positions_reader=lambda:[{"symbol":"AAPL"}],
                          orders_reader=lambda **kwargs:[])
        self.assertIsNone(d["open_position_unrealized_pl"])
    def test_rejects_bad_broker_payload(self):
        with self.assertRaises(ValueError):
            broker_activity(account_reader=lambda:{},positions_reader=lambda:[],
                            orders_reader=lambda **kwargs:{"oops":"no"})


if __name__=="__main__":
    unittest.main()
