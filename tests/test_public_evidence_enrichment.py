import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import httpx

from sentinel_evidence_enrichment import (
    fetch_recent_news, enrich_stock_news, enrich_fundamentals
)

NOW = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)


class PublicEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_alpaca_news_bounded_and_attributed(self):
        def handler(request):
            self.assertIn("symbols=AAPL", str(request.url))
            return httpx.Response(200, json={"news": [
                {"headline": "Company reports earnings",
                 "created_at": "2026-11-19T15:00:00Z",
                 "source": "Publication", "symbols": ["AAPL"],
                 "url": "https://example.com/article"},
                {"headline": "Unrelated market story",
                 "created_at": "2026-11-19T15:00:00Z",
                 "symbols": ["NVDA"]},
            ]})
        def factory(**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)
        with patch("sentinel_evidence_enrichment.paper_credentials",
                   return_value={"APCA-API-KEY-ID": "test", "APCA-API-SECRET-KEY": "test"}):
            result = await fetch_recent_news(["AAPL"], now=NOW, client_factory=factory)
        self.assertEqual(result["status"], "retrieved")
        self.assertEqual(len(result["articles"]), 1)
        self.assertEqual(result["articles"][0]["verification"], "PROVIDER_HEADLINE_ONLY_UNVERIFIED")

    async def test_news_provider_failure_stays_visible(self):
        def handler(request):
            return httpx.Response(403)
        def factory(**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)
        with patch("sentinel_evidence_enrichment.paper_credentials",
                   return_value={"APCA-API-KEY-ID": "test", "APCA-API-SECRET-KEY": "test"}):
            result = await fetch_recent_news(["AAPL"], now=NOW, client_factory=factory)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["articles"], [])

    async def test_per_company_news_provenance_not_inferred_sentiment(self):
        async def fetcher(symbols):
            return {"status": "retrieved", "articles": [
                {"headline": "Public headline", "symbols": ["AAPL"], "source": "Publication",
                 "published_at": NOW.isoformat()}]}
        result = await enrich_stock_news({"candidates": [{"symbol": "AAPL"},
                                                          {"symbol": "MSFT"}]},
                                        fetcher=fetcher)
        self.assertEqual(result["candidates"][0]["news_evidence"]["status"], "headlines_found")
        self.assertEqual(result["candidates"][1]["news_evidence"]["status"], "no_recent_headlines")
        self.assertNotIn("sentiment", result["candidates"][0]["news_evidence"])

    async def test_fundamental_period_metrics_are_source_attributed(self):
        async def lookup(symbol):
            return {
                "retrieved_at_utc": NOW.isoformat(),
                "data_quality": {"warnings": []},
                "financial_periods": {
                    "revenue": {"quarterly": {
                        "value": 200000, "period_end": "2026-09-30",
                        "filed": "2026-11-01"}},
                    "net_income": {"quarterly": {
                        "value": 30000, "period_end": "2026-09-30",
                        "filed": "2026-11-01"}},
                },
                "fundamentals_analysis": {"metrics": {
                    "quarterly_net_profit_margin": .15,
                    "liabilities_to_assets": .4,
                }},
            }
        result = await enrich_fundamentals({"candidates": [{"symbol": "AAPL"}]},
                                           lookup=lookup)
        info = result["candidates"][0]["fundamental_evidence"]
        self.assertEqual(info["status"], "reported")
        self.assertEqual(info["metrics"]["quarterly_revenue"]["value"], 200000)
        self.assertFalse(info["verified_independently"])

    async def test_missing_sec_remains_unavailable(self):
        async def broken(symbol):
            raise RuntimeError("SEC down")
        result = await enrich_fundamentals({"candidates": [{"symbol": "AAPL"}]},
                                           lookup=broken)
        self.assertEqual(result["candidates"][0]["fundamental_evidence"]["status"],
                         "unavailable")


if __name__ == "__main__":
    unittest.main()
