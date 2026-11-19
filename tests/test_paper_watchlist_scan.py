import datetime as dt
import unittest
from paper_watchlist_scan import scan_watchlist


class WatchlistScanTests(unittest.IsolatedAsyncioTestCase):
    async def test_scan_candidates(self):
        async def reader(**kwargs):
            symbol=kwargs["symbol"]
            start=dt.datetime(2026,10,1,tzinfo=dt.timezone.utc)
            bars=[]
            for i in range(25):
                close=120 if i==24 and symbol=="SPY" else 100
                bars.append({"timestamp":(start+dt.timedelta(days=i)).isoformat(),
                    "open":close,"high":close+1,"low":close-1,"close":close,"volume":1000})
            return {"bars":bars,"next_page_token":None}
        result=await scan_watchlist(symbols=("SPY","QQQ"),
            now=dt.datetime(2026,10,26,tzinfo=dt.timezone.utc),bar_reader=reader)
        self.assertEqual(result["confirmed_count"],1)
        self.assertFalse(result["execution_enabled"])

    async def test_failed_symbol_does_not_crash_batch(self):
        async def reader(**kwargs):
            raise ValueError("data unavailable")
        result=await scan_watchlist(symbols=("SPY",),bar_reader=reader)
        self.assertEqual(result["candidates"][0]["status"],"DATA_UNAVAILABLE")

    async def test_pagination_fails_closed(self):
        async def reader(**kwargs):
            return {"bars":[],"next_page_token":"more"}
        result=await scan_watchlist(symbols=("SPY",),bar_reader=reader)
        self.assertEqual(result["candidates"][0]["status"],"PAGINATED_DATA")


if __name__=="__main__":
    unittest.main()
