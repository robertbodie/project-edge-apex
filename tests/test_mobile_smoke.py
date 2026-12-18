"""Static mobile app checks: prevent blank-screen regressions before deployment."""
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest


class DashboardParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.scripts = []
        self.in_script = False

    def handle_starttag(self, tag, attrs):
        props = dict(attrs)
        if "id" in props:
            self.ids.append(props["id"])
        if tag == "script" and "src" not in props:
            self.in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            self.scripts.append(data)


class MobileSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = Path("static/index.html").read_text(encoding="utf-8")
        cls.parser = DashboardParser()
        cls.parser.feed(cls.html)
        cls.js = "\n".join(cls.parser.scripts)

    def test_no_duplicate_ids(self):
        self.assertEqual(len(self.parser.ids), len(set(self.parser.ids)))

    def test_every_static_dom_lookup_has_a_target(self):
        # All $('id') lookups must refer to elements present in the HTML.
        ids = set(self.parser.ids)
        lookups = set(re.findall(r"\$\(['\"]([A-Za-z][\w-]*)['\"]\)", self.js))
        self.assertFalse(lookups - ids, f"Missing dashboard elements: {sorted(lookups - ids)}")

    def test_authenticated_controls_are_wired(self):
        for control in ("cryptoRefresh", "cryptoScan", "cryptoValidate",
                        "cryptoExtended", "analystRun", "scan"):
            self.assertIn(control, self.parser.ids)
            self.assertIn(f"$('{control}').disabled=!connected", self.js)
            self.assertIn(f"$('{control}').addEventListener('click'", self.js)

    def test_briefing_action_runs_scan_when_connected(self):
        self.assertIn("apexBriefAction", self.parser.ids)
        self.assertIn("if(!token){showView('connection');return}", self.js)
        self.assertIn("$('scan').click()", self.js)
        self.assertIn("Scan opportunities", self.js)

    def test_apex_ai_page_allows_document_scrolling(self):
        # Automated brief + decision maps are above chat; a fixed viewport
        # with overflow hidden clipped the lower sections on iPhone Safari.
        active = self.html.split("#research:not(.hidden){", 1)[1].split("}", 1)[0]
        self.assertIn("position:relative", active)
        self.assertIn("overflow:visible", active)
        self.assertNotIn("position:fixed", active)
        self.assertNotIn("overflow:hidden", active)
        chat = self.html.split("#research .apex-conversation{", 1)[1].split("}", 1)[0]
        self.assertIn("overscroll-behavior:auto", chat)
        self.assertIn("-webkit-overflow-scrolling:touch", chat)
        self.assertIn(".foot{position:fixed", self.html)

    def test_paper_outcomes_connected_and_refreshed(self):
        for control in ("brokerMatchedTrades", "brokerMatchedPnl",
                        "brokerReviewCount", "brokerOutcomesStatus",
                        "brokerOutcomeRows"):
            self.assertIn(control, self.parser.ids)
        self.assertIn("/api/paper-autopilot/outcomes", self.js)
        self.assertIn("void loadPaperOutcomes()", self.js)

    def test_persistent_paper_performance_dashboard(self):
        ids=set(self.parser.ids)
        for name in ("performanceClosedCount", "performanceGrossPnl",
                     "performanceWinRate", "performanceProfitFactor",
                     "performanceWinCount", "performanceLossCount",
                     "performanceStatus", "performanceAssessment",
                     "performanceJournalRows", "apexPerformanceStatus",
                     "apexPerformanceBrief"):
            self.assertIn(name, ids)
        self.assertIn("/api/paper-autopilot/performance/sync", self.js)
        self.assertIn("/api/paper-autopilot/performance", self.js)
        self.assertIn("void loadPaperPerformance()", self.js)
        self.assertIn("No journal evidence loaded", self.html)

    def test_apex_chat_uses_backend_research_without_redundant_scan(self):
        script=self.js
        self.assertIn("apexChatSourceHealth", self.parser.ids)
        self.assertIn("result.saved_context", script)
        self.assertIn("result.research_cards", script)
        self.assertIn("/api/apex/chat", script)
        first=script.index("const askApex=async q=>")
        second=script.index("const pair=technicalPair(q);",first)
        self.assertNotIn("/api/crypto/scan", script[first:second])
        self.assertIn("setInterval(()=>{if(token",script)

    def test_stock_discovery_coverage_explains_scope(self):
        for name in ("apexStockCoverage","apexCoverageStatus"):
            self.assertIn(name, self.parser.ids)
        self.assertIn("rolling_coverage_24h",self.js)
        self.assertIn("unique stocks with historical analysis",self.js)
        self.assertIn("unique_snapshots_received_24h",self.js)
        self.assertIn("stock.status==='saved_scan'?candidates:[]",self.js)

    def test_broad_market_funnel_and_honest_source_labels(self):
        for control in ("apexFunnelReceived", "apexFunnelPrefilter",
                        "apexFunnelHistory", "apexFunnelCandidates"):
            self.assertIn(control, self.parser.ids)
        self.assertIn("unique_snapshots_received_24h", self.js)
        self.assertIn("stock.funnel", self.js)
        self.assertIn("not win odds",self.js)
        self.assertIn("No single scan examines the whole market",self.js)

    def test_explainable_apex_decisions_and_history_are_wired(self):
        ids=set(self.parser.ids)
        for name in ("apexDecisionCards","apexDecisionStatus",
                     "apexDecisionSummary","apexDecisionHistory",
                     "apexDecisionHistoryStatus"):
            self.assertIn(name, ids)
        self.assertIn("stock.decision_engine", self.js)
        self.assertIn("/api/apex/decision-history", self.js)
        self.assertIn("PAPER_TEST_CANDIDATE", self.js)
        self.assertIn("not win odds", self.js)
        self.assertIn("Decision memory", self.html)
        self.assertIn("All labels are research only", self.html)

    def test_apex_focused_navigation_preserves_deep_research_and_chat(self):
        ids=set(self.parser.ids)
        for name in ("apexHomePane","apexMarketsPane","apexChatPane",
                     "apexHomeExplore","apexHomeAsk","apexPrimaryTakeaway",
                     "apexHomeMarkets","apexDepthVault","apexDepthContents",
                     "apexMarketsLead"):
            self.assertIn(name,ids)
        for mode in ("home","markets","chat"):
            self.assertIn(f'data-apex-mode="{mode}"',self.html)
        self.assertIn("setupApexShell();",self.js)
        self.assertIn("showApexShell('home')",self.js)
        self.assertIn("markets.insertBefore(node,$('apexDepthVault'))",self.js)
        self.assertIn("chat.appendChild(assistant)",self.js)
        self.assertIn("source.append(sourceSummary,$('apexAutoBrief'),$('apexBriefUpdated'))",self.js)
        self.assertIn("showApexShell('chat');askApex(item.question)",self.js)
        self.assertIn("stock.status==='saved_scan'",self.js)
        self.assertIn("crypto.status==='saved_scan'",self.js)
        self.assertIn("No verified, current ideas to highlight",self.js)

    def test_broker_progressive_disclosure_and_real_observed_equity_only(self):
        ids=set(self.parser.ids)
        for name in ("brokerSessionChart","brokerEquityChange",
                     "brokerReadinessRecheck","brokerReadinessBadge"):
            self.assertIn(name,ids)
        self.assertIn("setupBrokerShell();",self.js)
        self.assertIn("brokerEquityHistory=[]",self.js)
        self.assertIn("updateBrokerSessionChart(d.equity)",self.js)
        self.assertIn("Session-only equity samples",self.html)
        self.assertIn("if(data.length<2)",self.js)
        self.assertIn("group(safety,null,'brokerSafetyDetails'",self.js)
        self.assertIn("group($('brokerPositions'),document.getElementById('brokerActivityDetails')",self.js)
        self.assertIn("loadBrokerReadiness",self.js)
        self.assertIn("Not verified",self.js)
        self.assertIn("readiness.ready_for_unattended_paper_execution===true",self.js)
        self.assertIn("Viewing or refreshing never authorizes orders",self.js)
        self.assertNotIn("sessionStorage",self.js)
        self.assertNotIn("localStorage",self.js)

    def test_recovery_script_has_one_shared_state_declaration(self):
        # Duplicate top-level let declarations crash all of Apex AI on iPhone.
        self.assertEqual(
            self.js.count("let apexRecoveryLast=0,apexRecoveryPending=false;"), 1)
        self.assertIn("async function requestApexStaleRecovery()",self.js)
        self.assertIn("function updateApexPulseSource(kind,source)",self.js)

    def test_research_pulse_is_always_above_all_apex_subtabs(self):
        ids=set(self.parser.ids)
        for target in ("apexPulseState", "apexPulseStocks",
                       "apexPulseCrypto", "apexPulseStockTime",
                       "apexPulseCryptoTime", "apexPulseCheck",
                       "apexRecoveryStatus"):
            self.assertIn(target,ids)
        pulse=self.html.index('class="apex-data-pulse"')
        home=self.html.index('id="apexHomePane"')
        self.assertLess(pulse,home)
        self.assertIn("updateApexPulseSource('stock',stock)",self.js)
        self.assertIn("updateApexPulseSource('crypto',crypto)",self.js)
        self.assertIn("stock.status==='saved_scan'",self.js)
        self.assertIn("source.status==='stale'",self.js)
        self.assertIn("if(!token){showView('connection');return}",self.js)
        self.assertIn("void refreshApexBrief(true)",self.js)
        self.assertIn("scheduleApexRecoveryFollowup()",self.js)
        self.assertIn("Results appear only after verified scans are saved",self.js)

    def test_ios_app_shell_revalidates_after_deployment(self):
        app=Path("app.py").read_text(encoding="utf-8")
        sw=Path("static/sw.js").read_text(encoding="utf-8")
        self.assertIn('headers={"Cache-Control": "no-store, max-age=0"',app)
        self.assertIn("'Service-Worker-Allowed': '/'",app)
        self.assertIn("const CACHE='edge-apex-shell-v2'",sw)
        self.assertIn("fetch(e.request,{cache:'no-store'})",sw)
        self.assertIn("caches.match(e.request)",sw)
        self.assertIn("u.pathname.startsWith('/api/')",sw)

    def test_auto_recovery_is_opt_in_to_authenticated_staleness(self):
        self.assertIn("apexRecoveryStatus",self.parser.ids)
        self.assertIn("requestApexStaleRecovery()",self.js)
        self.assertIn("'/api/sentinel/recovery'",self.js)
        self.assertIn("Date.now()-apexRecoveryLast<15*60000",self.js)
        self.assertIn("stock.status==='saved_scan'&&crypto.status==='saved_scan'",self.js)
        self.assertIn("Background research recovery queued",self.js)
        self.assertIn("Results appear only after verified scans are saved",self.js)
        self.assertNotIn("broker_orders_submitted",self.js[self.js.index("async function requestApexStaleRecovery"):self.js.index("let apexBriefLast=")])

    def test_ops_dry_run_workflow_checks_paper_only_host_first(self):
        source=Path(".github/workflows/paper-autopilot-dry-run.yml").read_text()
        self.assertIn("SENTINEL_API_URL",source)
        self.assertIn("SENTINEL_EDGE_TOKEN",source)
        self.assertIn("/api/health",source)
        self.assertIn("/api/paper-autopilot/run",source)
        self.assertIn("paper_orders_submitted",source)
        self.assertIn("Dry-run route missing",source)

    def test_no_token_persistence_in_browser_storage(self):
        self.assertNotIn("localStorage", self.js)
        self.assertNotIn("sessionStorage", self.js)

    def test_research_labels_do_not_claim_predictions(self):
        self.assertIn("No AI model", self.html)
        self.assertIn("Not independent validation", self.html)


if __name__ == "__main__":
    unittest.main()
