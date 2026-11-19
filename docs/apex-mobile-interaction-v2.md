# EDGE Apex mobile UX — focused portfolio and intelligence

## Source reference
User-provided 26-second Coinbase iPhone recording from November 18, 2026.
Observed interactions: a large equity-and-chart home view; compact horizontal
market-navigation categories; a scrollable stock-market heatmap; topic chips;
small browseable asset cards; separate portfolio, discovery and prediction
surfaces with persistent bottom navigation. The recording did not show the
Coinbase agent, AI trade reasoning, or independent proof of live trading logic.
We adapt progressive disclosure and navigation patterns without copying
Coinbase branding, proprietary charts or claiming their functionality.

## Apex AI (unchanged bottom tab)
One primary view split into three in-page controls:
- **For you:** A short research status with a source freshness note, a small
  set of currently supported stock/crypto research chips, and quick access to
  exploring signals or chat. Chips exist only when the saved scans are fresh.
- **Markets:** Latest persisted research candidates and explainable,
  source-attributed research verdicts. Deep coverage, decision history,
  experimental paper evaluations, charts, SEC and diagnostics are
  intentionally tucked in a **closed** advanced disclosure by default.
- **Ask Apex:** An open-ended existing Groq research chat with ready-made
  prompts. Clicking a source-specific asset chip asks the assistant about
  that symbol's available evidence and limitations. The assistant cannot
  place broker orders.

No new pages, trading privileges or source entitlements. Data provider outages
and stale scans remain visible, but repetitive warning text is collapsed
into source details rather than dominating the page. No fake stock/crypto
quotes, fake heatmap, fabricated AI opinions or market predictions.

## Broker
The genuine Alpaca **PAPER** account equity is the lead visual. A session-only
SVG trend uses snapshots fetched during the currently open page, starts only
after a second verified observation at least 15 seconds later, has no fake
backfill, and never equates equity change to realized strategy P&L.
Buying power and positions remain visible. More complex positions, orders,
execution activity, outcomes and performance are in accessible expandable
sections. All preexisting data endpoints and controls remain connected.

The formerly opaque six orange autopilot warnings are now a collapsed
**Automation readiness** section. Each check can be opened to explain
what it means and how it may be verified. All six statuses come from the
conservative existing backend readiness response; manually opening a
disclosure or clicking Recheck **cannot** change a status to Verified,
authorize orders, or prove a strategy profitable. The backend currently
defaults all six operational prerequisites to unverified until independent
verifiers are implemented.

## Verification
CI compiles Python, runs mobile JavaScript syntax and static mobile
DOM/regression tests. Manually inspect on iPhone Safari and installed PWA:
1. Open Apex AI: the For you overview should fit without forcing a long
   scroll through metrics; switch to Markets and Chat, tap a research chip
   (when a fresh one exists), and open then close Deep research.
2. Follow Ask Apex prompt chips and send a typed follow-up; navigate away
   and return, preserving the session conversation.
3. Switch to Broker, observe the paper portfolio summary; refresh twice
   more than 15 seconds apart and confirm the chart reflects only the
   actual observed values, not a 24h performance line.
4. Tap Positions, Activity and Readiness; inspect all six help details,
   recheck evidence, and verify no new execution toggle appears.
5. Test narrow mobile widths and iOS safe area with bottom navigation.
6. Verify backend deployment, scheduled market scans, Render auth and the
   separate operational blockers tracked in GitHub issue #134.

This is a UX improvement, not a claim that Render has deployed the new
version or that stale production market sources are fixed.
