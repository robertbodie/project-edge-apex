import unittest
from unittest.mock import patch
from sentinel_ai_briefs import brief_evidence, fallback_brief, enrich_with_ai

class BriefTests(unittest.IsolatedAsyncioTestCase):
    def test_evidence_only_whitelisted_fields(self):
        e=brief_evidence({"symbol":"AAPL","stage":"watch","secret":"ignore",
            "indicators":{"momentum_20_percent":3.5,"injected":"ignore"},
            "sec_research":{"company":"Apple","filings":[{"form":"8-K","filed_at":"2026-11-18","document_url":"https://example.com"}]}})
        self.assertNotIn("secret",str(e))
        self.assertNotIn("document_url",str(e))
        self.assertEqual(e["sec_filings"][0]["form"],"8-K")

    def test_fallback_does_not_claim_catalyst(self):
        b=fallback_brief({"symbol":"AAPL","momentum_20_percent":3.5})
        self.assertEqual(b["status"],"evidence_only")
        self.assertIn("do not establish a catalyst",b["potential_drivers"])

    async def test_no_key_uses_deterministic_fallback(self):
        with patch.dict("os.environ",{"GROQ_API_KEY":""}):
            p=await enrich_with_ai({"candidates":[{"symbol":"AAPL","indicators":{}}]})
        self.assertEqual(p["candidates"][0]["research_brief"]["provider"],"deterministic")

if __name__=="__main__":
    unittest.main()
