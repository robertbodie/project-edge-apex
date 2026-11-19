import unittest
from datetime import datetime, timedelta, timezone

from paper_context_policy import assess_context


NOW = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)


def base(symbol="AAPL"):
    return {
        "symbol": symbol,
        "fundamental_evidence": {
            "status": "reported",
            "metrics": {
                "quarterly_net_profit_margin": .16,
                "liabilities_to_assets": .42,
            },
        },
        "news_evidence": {"status": "no_recent_headlines", "headlines": []},
        "insider_intelligence": {"status": "transactions_parsed",
                                "verified_transactions": []},
    }


class ContextPolicyTests(unittest.TestCase):
    def test_uses_positive_financials_without_pretending_confidence_probability(self):
        result = assess_context(base(), now=NOW)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["ranking_points"], 2)
        self.assertNotIn("confidence", result)

    def test_insider_buy_is_public_weak_support_only(self):
        d = base()
        d["insider_intelligence"]["verified_transactions"] = [{
            "direction": "open_market_purchase",
            "transaction_date": "2026-11-17",
        }]
        result = assess_context(d, now=NOW)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["ranking_points"], 3)
        self.assertIn("reported_recent_open_market_insider_purchase",
                      result["context_notes"])

    def test_recent_unverified_headline_blocks_for_review(self):
        d = base()
        d["news_evidence"] = {"status": "headlines_found", "headlines": [{
            "headline": "Company announces possible Chapter 11 restructuring",
            "published_at": NOW.isoformat(),
        }]}
        result = assess_context(d, now=NOW)
        self.assertFalse(result["eligible"])
        self.assertIn("unverified_major_news_event_requires_review",
                      result["block_reasons"])

    def test_stale_headline_not_a_new_blocker(self):
        d = base()
        d["news_evidence"] = {"status": "headlines_found", "headlines": [{
            "headline": "Company files for Chapter 11",
            "published_at": (NOW - timedelta(days=5)).isoformat(),
        }]}
        self.assertTrue(assess_context(d, now=NOW)["eligible"])

    def test_missing_news_is_not_considered_bullish(self):
        d = base()
        d["news_evidence"] = {"status": "unavailable", "headlines": []}
        result = assess_context(d, now=NOW)
        self.assertFalse(result["eligible"])
        self.assertIn("news_coverage_unavailable", result["block_reasons"])

    def test_missing_company_fundamentals_blocks_equity(self):
        d = base()
        d["fundamental_evidence"] = {"status": "unavailable"}
        self.assertIn("fundamentals_unavailable",
                      assess_context(d, now=NOW)["block_reasons"])

    def test_etf_exempts_company_fundamentals_but_not_news(self):
        d = base("SPY")
        d["fundamental_evidence"] = {"status": "unavailable"}
        self.assertTrue(assess_context(d, now=NOW)["eligible"])
        self.assertEqual(assess_context(d, now=NOW)["ranking_points"], 0)

    def test_deep_negative_margin_blocks(self):
        d = base()
        d["fundamental_evidence"]["metrics"]["quarterly_net_profit_margin"] = -.32
        self.assertIn("severely_negative_quarterly_margin",
                      assess_context(d, now=NOW)["block_reasons"])


if __name__ == "__main__":
    unittest.main()
