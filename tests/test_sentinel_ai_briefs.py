import unittest
import json
import httpx
from unittest.mock import patch
from sentinel_ai_briefs import brief_evidence, fallback_brief, enrich_with_ai, parse_brief_json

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

    def test_parse_plain_or_fenced_json_without_accepting_prose(self):
        payload = '{"summary":"Observed.","potential_drivers":"Investigate.","risks":"Uncertain."}'
        self.assertEqual(parse_brief_json(payload)["summary"], "Observed.")
        self.assertEqual(parse_brief_json("```json\\n" + payload + "\\n```")["summary"], "Observed.")
        with self.assertRaises(ValueError):
            parse_brief_json("Explanation: " + payload)

    async def test_no_key_uses_deterministic_fallback(self):
        with patch.dict("os.environ",{"GROQ_API_KEY":""}):
            p=await enrich_with_ai({"candidates":[{"symbol":"AAPL","indicators":{}}]})
        self.assertEqual(p["candidates"][0]["research_brief"]["provider"],"deterministic")


    async def test_groq_400_json_mode_retries_without_response_format(self):
        requests = []
        def handler(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                return httpx.Response(400, json={"error": {"message": "unsupported response format"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
                "summary": "AAPL screened for technical research.",
                "potential_drivers": "Investigate the recent technical setup.",
                "risks": "Sampled IEX data may omit trades."
            })}}]})
        def factory(**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)
        with patch.dict("os.environ", {"GROQ_API_KEY": "test-key"}), patch(
            "sentinel_ai_briefs.resolve_model", return_value="llama-3.3-70b-versatile"
        ):
            result = await enrich_with_ai({"candidates": [{"symbol": "AAPL"}]}, client_factory=factory)
        self.assertEqual(len(requests), 2)
        self.assertIn("response_format", requests[0])
        self.assertNotIn("response_format", requests[1])
        self.assertEqual(result["candidates"][0]["research_brief"]["provider"], "Groq")
        self.assertFalse(result["candidates"][0]["research_brief"]["trading_enabled"])

    async def test_groq_second_400_keeps_safe_fallback_and_status(self):
        requests = []
        def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(400, json={"error": {"message": "rejected"}})
        def factory(**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)
        with patch.dict("os.environ", {"GROQ_API_KEY": "test-key"}), patch(
            "sentinel_ai_briefs.resolve_model", return_value="llama-3.3-70b-versatile"
        ):
            result = await enrich_with_ai({"candidates": [{"symbol": "AAPL"}]}, client_factory=factory)
        brief = result["candidates"][0]["research_brief"]
        self.assertEqual(len(requests), 2)
        self.assertEqual(brief["provider"], "deterministic")
        self.assertEqual(brief["failure_reason"], "groq_bad_request")
        self.assertEqual(brief["provider_http_status"], 400)
        self.assertFalse(brief["trading_enabled"])

if __name__=="__main__":
    unittest.main()
