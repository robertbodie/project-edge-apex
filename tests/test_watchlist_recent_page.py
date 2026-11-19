import datetime as dt
import unittest
from unittest.mock import patch
from paper_watchlist_scan import scan_watchlist


class PaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_older_pages_do_not_block_recent_candle_analysis(self):
        now=dt.datetime(2026,11,19,16,tzinfo=dt.timezone.utc)
        async def reader(**kwargs):
            return {"bars":[{"timestamp":"2026-11-18T00:00:00+00:00"}],
                    "next_page_token":"older-bars-token"}
        with patch("paper_watchlist_scan.scan_daily_breakout",return_value={"symbol":"SPY","status":"INSUFFICIENT_DATA","confirmed":False}) as scanner:
            result=await scan_watchlist(symbols=("SPY",),now=now,bar_reader=reader)
        scanner.assert_called_once()
        self.assertEqual(result["candidates"][0]["status"],"INSUFFICIENT_DATA")
        self.assertEqual(result["confirmed_count"],0)


if __name__=="__main__":
    unittest.main()
