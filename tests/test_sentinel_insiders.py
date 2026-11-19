import unittest
from datetime import date
from sentinel_insiders import summarize_insider_filings

class InsiderTests(unittest.TestCase):
    def test_form4_is_not_claimed_as_purchase(self):
        data={"filings":[{"form":"4","filed_at":"2026-11-01","document_url":"https://www.sec.gov/Archives/example"},
                         {"form":"10-Q","filed_at":"2026-11-02"}]}
        result=summarize_insider_filings(data,as_of=date(2026,11,18))
        self.assertEqual(result["filing_count"],1)
        self.assertEqual(result["filings"][0]["age_days"],17)
        self.assertEqual(result["filings"][0]["transaction_direction"],"unknown")
        self.assertEqual(result["verified_transactions"],[])
    def test_missing_sec_is_unavailable(self):
        self.assertEqual(summarize_insider_filings({"status":"unavailable"})["status"],"unavailable")

if __name__=="__main__":
    unittest.main()
