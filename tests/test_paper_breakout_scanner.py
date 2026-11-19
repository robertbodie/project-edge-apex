import datetime as dt
import unittest
from paper_breakout_scanner import scan_daily_breakout


def candles(breakout=True):
    start=dt.datetime(2026,10,1,tzinfo=dt.timezone.utc)
    rows=[]
    for i in range(25):
        close=120 if i==24 and breakout else 100
        rows.append({"timestamp":(start+dt.timedelta(days=i)).isoformat(),
                     "open":close,"high":close+1,"low":close-1,
                     "close":close,"volume":1000})
    return rows


class ScannerTests(unittest.TestCase):
    def test_confirmed_closed_daily_breakout(self):
        x=scan_daily_breakout(candles(),symbol="SPY",now=dt.datetime(2026,10,26,tzinfo=dt.timezone.utc))
        self.assertEqual(x["status"],"BREAKOUT_CANDIDATE")
        self.assertTrue(x["confirmed"])
        self.assertFalse(x["strategy_validated"])

    def test_no_breakout(self):
        self.assertFalse(scan_daily_breakout(candles(False),symbol="SPY",now=dt.datetime(2026,10,26,tzinfo=dt.timezone.utc))["confirmed"])

    def test_current_day_bar_not_confirmed(self):
        self.assertFalse(scan_daily_breakout(candles(),symbol="SPY",now=dt.datetime(2026,10,25,tzinfo=dt.timezone.utc))["confirmed"])

    def test_stale_bar_not_confirmed(self):
        self.assertFalse(scan_daily_breakout(candles(),symbol="SPY",now=dt.datetime(2026,11,18,tzinfo=dt.timezone.utc))["confirmed"])

    def test_unsorted_rejected(self):
        rows=candles()
        rows[-1],rows[-2]=rows[-2],rows[-1]
        with self.assertRaises(ValueError):
            scan_daily_breakout(rows,symbol="SPY")


if __name__=="__main__":
    unittest.main()
