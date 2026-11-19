"""Offline evidence fusion tests: fail-closed ranking, source contradictions and memory."""
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from apex_decision_engine import (
    VERSION, assess_stock, evaluate_stock_scan, crypto_research_decisions,
)
from apex_intelligence_brief import build_persisted_brief, get_persisted_decision_history
from apex_chat_context import compact_saved_brief


NOW = datetime(2026,11,19,21,0,tzinfo=timezone.utc)


def candidate(**changes):
    result={
        "symbol":"AAPL", "stage":"confirmed_breakout",
        "as_of":(NOW-timedelta(days=1)).isoformat(),
        "conditions_met":5,"conditions_total":6,
        "resistance_20":112.25,"support_20":99.5,
        "indicators":{"relative_volume":1.8, "momentum_20_percent":6.0},
        "fundamental_evidence":{"status":"reported",
            "metrics":{"quarterly_net_profit_margin":0.18,
                       "liabilities_to_assets":0.42}},
        "news_evidence":{"status":"no_recent_headlines","headlines":[]},
        "insider_intelligence":{"status":"no_verified_transactions",
                                "verified_transactions":[]},
    }
    result.update(changes)
    return result


class DecisionEngineTests(unittest.TestCase):
    def test_confirmed_setup_passes_research_gate_only(self):
        result=assess_stock(candidate(), now=NOW)
        self.assertEqual(result["label"],"PAPER_TEST_CANDIDATE")
        self.assertFalse(result["trading_enabled"])
        self.assertFalse(result["execution_authorized"])
        self.assertLessEqual(result["priority_points"],10)
        self.assertIn("not_win_probability",result["score_meaning"])
        self.assertIn("daily_relative_volume_confirmed",result["reasons"])
        self.assertEqual(result["historical_resistance"],112.25)
        self.assertIn("separate broker", " ".join(result["watch_next"]))

    def test_conflicting_fundamentals_demote_breakout_without_short_signal(self):
        item=candidate(fundamental_evidence={
            "status":"reported",
            "metrics":{"quarterly_net_profit_margin":-0.29,
                       "liabilities_to_assets":1.23}})
        result=assess_stock(item,now=NOW)
        self.assertEqual(result["label"],"WATCH")
        self.assertIn("severely_negative_reported_quarterly_margin",
                      result["contradictions"])
        self.assertEqual(result["stage"],"confirmed_breakout")
        self.assertNotIn("SELL",str(result).upper())

    def test_unknown_financial_news_is_not_assumed_good(self):
        item=candidate(news_evidence={"status":"unavailable"},
                       fundamental_evidence={"status":"unavailable"})
        result=assess_stock(item,now=NOW)
        self.assertEqual(result["label"],"WATCH")
        self.assertIn("news_coverage_unavailable",result["data_gaps"])
        self.assertIn("fundamentals_coverage_unavailable",result["data_gaps"])

    def test_urgent_unverified_publisher_headline_requires_review(self):
        item=candidate(news_evidence={"status":"headlines_found","headlines":[{
            "headline":"Unverified bankruptcy rumor",
            "published_at":(NOW-timedelta(hours=3)).isoformat()}]})
        result=assess_stock(item,now=NOW)
        self.assertEqual(result["label"],"WATCH")
        self.assertIn("unverified_major_headline_requires_human_review",
                      result["contradictions"])
        self.assertNotIn("bankruptcy",result["reasons"])

    def test_technical_conditions_and_trend_are_real_gates(self):
        insufficient=assess_stock(candidate(conditions_met=2),now=NOW)
        self.assertEqual(insufficient["label"],"WATCH")
        negative=assess_stock(candidate(indicators={
            "relative_volume":1.6,"momentum_20_percent":-4}),now=NOW)
        self.assertEqual(negative["label"],"WATCH")
        self.assertIn("bearish_20_day_momentum_vs_long_setup",
                      negative["contradictions"])

    def test_bad_or_missing_daily_bar_rejected(self):
        for stamp in (None, "bad date", (NOW-timedelta(days=9)).isoformat(),
                      (NOW+timedelta(days=1)).isoformat()):
            row=assess_stock(candidate(as_of=stamp),now=NOW)
            self.assertEqual(row["label"],"REJECT")
            self.assertFalse(row["execution_authorized"])

    def test_no_setup_rejected_and_watch_stage_is_watch(self):
        self.assertEqual(assess_stock(candidate(stage="no_setup"),now=NOW)["label"],
                         "REJECT")
        self.assertEqual(assess_stock(candidate(stage="developing"),now=NOW)["label"],
                         "WATCH")

    def test_etf_does_not_require_company_insider_or_xbrl(self):
        item=candidate(symbol="SPY",fundamental_evidence={"status":"not_checked"},
                       insider_intelligence={"status":"not_checked"})
        row=assess_stock(item,now=NOW)
        self.assertEqual(row["label"],"PAPER_TEST_CANDIDATE")
        self.assertEqual(row["source_status"]["fundamentals"],"not_applicable_etf")

    def test_valid_public_insider_purchase_is_context_not_authority(self):
        item=candidate(insider_intelligence={
            "status":"transactions_parsed","verified_transactions":[{
                "direction":"open_market_purchase",
                "transaction_date":(NOW-timedelta(days=3)).date().isoformat()}]})
        row=assess_stock(item,now=NOW)
        self.assertIn("reported_recent_open_market_insider_purchase",row["reasons"])
        self.assertFalse(row["execution_authorized"])

    def test_scan_freezes_verdicts_after_enrichment(self):
        payload={"candidates":[candidate(stage="developing"),
                               candidate(symbol="TSLA")],
                 "status":"complete"}
        result=evaluate_stock_scan(payload,now=NOW)
        saved=deepcopy(result["apex_decision_engine"])
        self.assertEqual(saved["version"],VERSION)
        self.assertEqual(saved["evaluated_count"],2)
        self.assertEqual(saved["counts"]["PAPER_TEST_CANDIDATE"],1)
        self.assertEqual(saved["counts"]["WATCH"],1)
        self.assertEqual(saved["decisions"][0]["symbol"],"TSLA")
        self.assertFalse(saved["execution_authorized"])
        result["candidates"][1]["stage"]="no_setup"
        self.assertEqual(result["apex_decision_engine"],saved)

    def test_crypto_never_receives_paper_order_authority(self):
        rows=[{"pair":"BTC-USD","status":"analyzed",
               "classification":"positive_momentum"},
              {"pair":"ETH-USD","status":"analyzed",
               "classification":"no_setup"}]
        fresh=crypto_research_decisions(rows,scan_at=NOW.isoformat(),now=NOW)
        self.assertEqual([x["label"] for x in fresh],["WATCH","REJECT"])
        self.assertTrue(all(not x["execution_authorized"] for x in fresh))
        stale=crypto_research_decisions(
            rows,scan_at=(NOW-timedelta(hours=5)).isoformat(),now=NOW)
        self.assertTrue(all(x["label"]=="REJECT" for x in stale))

    def test_persisted_brief_and_chat_use_saved_not_recomputed_decisions(self):
        item=candidate()
        scan=evaluate_stock_scan({"candidates":[item],"analyzed_count":12,
                     "candidate_count":1},now=NOW-timedelta(minutes=10))
        row={"recorded_at":NOW-timedelta(minutes=10),"payload":scan}
        result=build_persisted_brief(row,None,now=NOW)
        engine=result["stock"]["decision_engine"]
        self.assertEqual(engine["status"],"stored")
        self.assertEqual(engine["counts"]["PAPER_TEST_CANDIDATE"],1)
        self.assertFalse(engine["execution_authorized"])
        brief=compact_saved_brief(result)
        self.assertEqual(brief["stock"]["apex_research_decisions"]["decisions"][0]["symbol"],"AAPL")
        self.assertNotIn("fundamental_evidence",str(brief))
        old=build_persisted_brief(row,None,now=NOW+timedelta(hours=3))
        self.assertEqual(old["stock"]["decision_engine"]["status"],"stored_stale")
        self.assertEqual(old["stock"]["decision_engine"]["decisions"][0]["symbol"],"AAPL")

    def test_prior_scans_are_not_fabricated_or_backfilled(self):
        row={"recorded_at":NOW,"payload":{"candidates":[candidate()]}}
        result=build_persisted_brief(row,None,now=NOW)
        self.assertEqual(result["stock"]["decision_engine"]["status"],"not_yet_recorded")
        self.assertEqual(result["stock"]["decision_engine"]["decisions"],[])


class _FakeCursor:
    def __init__(self, rows):self.rows=rows;self.commands=[]
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def execute(self,sql):self.commands.append(sql)
    def fetchall(self):return self.rows


class _FakeDB:
    def __init__(self, rows):
        self.cur=_FakeCursor(rows)
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def cursor(self):return self.cur


class StoredHistoryTests(unittest.TestCase):
    def test_history_is_bounded_read_only_and_without_backfill(self):
        row={"recorded_at":NOW,"payload":evaluate_stock_scan(
            {"candidates":[candidate()]},now=NOW)}
        db=_FakeDB([{"recorded_at":NOW-timedelta(minutes=20),
                     "payload":{"candidates":[]}}, row])
        with patch("apex_intelligence_brief.connection",return_value=db):
            result=get_persisted_decision_history()
        self.assertEqual(result["snapshots_with_decisions"],1)
        self.assertFalse(result["retroactive_backfill"])
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(result["recent_snapshots"][0]["decisions"][0]["symbol"],"AAPL")
        self.assertTrue(all(s.strip().startswith("SELECT") for s in db.cur.commands))
        self.assertIn("LIMIT 16",db.cur.commands[0])


if __name__=="__main__":
    unittest.main()
