import unittest
from datetime import date
from sentinel_filings import extract_recent_filings

class SecFilingsTests(unittest.TestCase):
    def test_public_filing_and_link(self):
        payload = {"cik": 320193, "filings": {"recent": {
            "form": ["8-K", "10-Q", "S-1"],
            "filingDate": ["2026-11-17", "2026-08-01", "2026-11-17"],
            "accessionNumber": ["0000320193-26-000001"] * 3,
            "primaryDocument": ["report.htm"] * 3}}}
        rows = extract_recent_filings(payload, "AAPL", today=date(2026,11,18))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["form"], "8-K")
        self.assertIn("www.sec.gov/Archives/edgar/data/320193/", rows[0]["document_url"])

    def test_invalid_document_ignored(self):
        payload = {"cik": 1, "filings": {"recent": {
            "form": ["4"], "filingDate": ["2026-11-18"],
            "accessionNumber": ["0000000001-26-000001"],
            "primaryDocument": ["../bad"]}}}
        self.assertEqual(extract_recent_filings(payload, "TEST", today=date(2026,11,18)), [])

    def test_missing_fields_rejected(self):
        with self.assertRaises(ValueError):
            extract_recent_filings({"filings": {"recent": {}}}, "AAPL")

if __name__ == "__main__":
    unittest.main()
