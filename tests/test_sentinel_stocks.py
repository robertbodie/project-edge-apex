import unittest
from sentinel_stocks import summarize

class StockScanTests(unittest.TestCase):
    def test_preserves_evidence_and_research_only(self):
        result = summarize({"ranked_candidates": [{"symbol":"XYZ","stage":"watch",
            "indicators":{"momentum_20_percent":4.2},"as_of":"2026-11-18"}],
            "analyzed_count":12,"candidate_count":1,"status":"complete"})
        self.assertEqual(result["candidates"][0]["symbol"],"XYZ")
        self.assertFalse(result["trading_enabled"])
        self.assertEqual(result["analyzed_count"],12)

    def test_invalid_payload(self):
        with self.assertRaises(ValueError):
            summarize({"ranked_candidates":None})

if __name__=="__main__":
    unittest.main()
