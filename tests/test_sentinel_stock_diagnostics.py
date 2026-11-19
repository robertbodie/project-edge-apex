import unittest
from sentinel_stocks import scan_diagnostics

class StockDiagnosticsTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(scan_diagnostics({"candidates":[]})["verified_insider_transactions"],0)

    def test_real_evidence_counts(self):
        data={"candidates":[{"symbol":"TEST","sec_research":{"filings":[]},"research_brief":{"status":"ai_generated_unverified_interpretation"},
            "insider_intelligence":{"documents_checked":2,"documents_unavailable":1,
            "verified_transactions":[{"direction":"open_market_purchase"}]}}]}
        summary=scan_diagnostics(data)
        self.assertEqual(summary["sec_candidates_checked"],1)
        self.assertEqual(summary["ai_briefs_generated"],1)
        self.assertEqual(summary["form4_documents_checked"],2)
        self.assertEqual(summary["form4_documents_unavailable"],1)
        self.assertEqual(summary["verified_insider_transactions"],1)

if __name__=="__main__":
    unittest.main()
