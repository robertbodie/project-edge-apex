import unittest
from sentinel_stocks import filing_brief, enrich_candidates

class SecEnrichmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_enriches_only_bounded_top_candidates(self):
        calls=[]
        async def lookup(ticker):
            calls.append(ticker)
            return {"company":"Example Corp","count":1,"filings":[{"form":"8-K",
                "filed_at":"2026-11-18","document_url":"https://www.sec.gov/test"}]}
        data={"candidates":[{"symbol":"AAA"},{"symbol":"BBB"},{"symbol":"CCC"}]}
        result=await enrich_candidates(data,lookup=lookup,max_lookups=2)
        self.assertEqual(calls,["AAA","BBB"])
        self.assertEqual(result["candidates"][0]["sec_research"]["company"],"Example Corp")
        self.assertNotIn("sec_research",result["candidates"][2])
        self.assertIn("not_catalyst_confirmation",result["candidates"][0]["sec_research"]["interpretation"])

    async def test_sec_outage_does_not_abort_scan(self):
        async def failed(ticker):
            raise RuntimeError("SEC unavailable")
        result=await enrich_candidates({"candidates":[{"symbol":"AAA"}]},lookup=failed)
        self.assertEqual(result["candidates"][0]["sec_research"]["status"],"unavailable")

    def test_filing_types_not_inferred_as_positive(self):
        brief=filing_brief({"company":"Test","count":1,"filings":[{"form":"4",
            "filed_at":"2026-11-18","document_url":"https://www.sec.gov/filing"}]})
        self.assertIn("intent require",brief["filings"][0]["meaning"])
        self.assertIn("not been analyzed",brief["summary"])

if __name__=="__main__":
    unittest.main()
