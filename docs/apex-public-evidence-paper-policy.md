# EDGE Apex public-evidence filter (experimental Alpaca paper only)

## Intent

EDGE Apex will not merely *display* fundamental, news and insider research.
When a **confirmed technical daily breakout** appears, the experimental paper
runner gathers additional public evidence before proposing the trade:

1. Alpaca public stock-news headlines (up to eight retained per symbol).
2. SEC XBRL issuer-reported financial facts for individual companies.
3. SEC EDGAR Form 4 public insider transactions when documents and XML are available.
4. Existing broker, closed-bar signal, fresh IEX price, position-sizing and
   loss-limit protections, all rechecked on the actual order path.

Only publicly available disclosures are used. The app does not have access to
material nonpublic information.

## Mechanical selection policy

- A **recent unverified headline** containing high-impact event keywords
  (bankruptcy, delisting, trading halt, going concern, fraud investigation)
  results in a paper-only **HOLD for review**, not a claim that the event occurred.
- If the Alpaca news API is unavailable, the paper entry is **blocked**, not
  interpreted as "no bad news."
- Individual-stock entries require returned SEC financial metrics status.
  A quarterly net margin below -20% blocks experimental entry; a positive
  reported margin adds one **research-ranking point**. Liabilities/assets
  up to 0.6 adds one point; more than 1 adds a review note, not a definitive
  rejection (different industries have different normal balance sheets).
- A **verified, dated public Form 4 open-market purchase** from the prior
  90 days adds at most one ranking point. Sales, grants and unverified filing
  metadata are not treated as bearish or bullish predictions.
- SPY, QQQ and IWM are ETFs: single-company XBRL and Form 4 checks do not apply;
  news coverage is still required.
- The engine evaluates at most three technical candidates per tick to bound
  external requests, reports omitted candidates and then prioritizes eligible
  candidates by the evidence points described above.
- Missing evidence is never a positive signal. Missing required news or company
  financial coverage prevents that experimental paper entry.
- This can substantially **reduce trade frequency**, particularly if Alpaca
  news access or SEC_USER_AGENT configuration is incomplete.

All rules are experimental **risk filters and research ordering**, not proven
alpha, calibrated probabilities, or independently tested strategy validation.
Only Alpaca **paper** orders are authorized by the existing server flags.
Nothing in the change adds live-money execution or modifies the original
0.5% risk budget / three-position limit / loss guard.

## Data provenance and monitoring

The existing scheduled Sentinel stock scan now attempts bounded financial/news
enrichment, preserves public insider-form parsing, and provides each source's
availability status in the saved AI briefing. The paper execution tick obtains
fresh context separately **at decision time** for confirmed breakout candidates.
Do not equate an old stored briefing with the current execution decision.

GitHub Actions logs the paper context eligibility, source coverage and blocked
reasons. The broker activity dashboard remains the authority for actual orders
and fills. No recorded order => no broker-confirmed trade.

Review execution rejects, evidence outages, false negatives, slippage and
paper returns over a meaningful forward-testing sample before changing filters
or claiming they improve results. An independent news story is not independently
verified solely because Alpaca distributes its headline.

## Persistent decision ledger (after deployment)

The experimental tick creates a PostgreSQL run record before scanning; the
writer persists each confirmed candidate's gate result, source health,
evidence-ranking points and bounded reason codes. For an approved paper order,
it records `APPROVED_FOR_PAPER_SUBMISSION` **before** the broker POST, then
records the reported submission outcome. A database write failure fails closed
before a new order request. The endpoint is authenticated:
`GET /api/paper-autopilot/decisions`. Apex AI shows this ledger on its second
screen and refreshes it automatically while the app is visible.

The ledger is a **decision audit**, not a broker fill history, verified P/L,
or independent trading-strategy validation. If execution is interrupted after
an order attempt, the run is marked for reconciliation when the database is
available, but an outage can leave it marked RUNNING. Consult the immutable
order claim and actual Alpaca broker orders to resolve uncertainty. A
`SUBMITTED` status does not establish that the trade filled.

Only source availability labels, ranking points, sanitized reasons and
broker order IDs are stored. Raw headlines, filings, model outputs and
broker account credentials are not persisted by this ledger. Existing paper
execution opt-in flags and risk limits remain unchanged.

## Broker-matched trade outcomes (read-only)

Authenticated `GET /api/paper-autopilot/outcomes` compares up to 40 most recent
EDGE paper order claims against up to 500 recent orders fetched from the fixed
Alpaca **paper** base URL. It never sends orders or changes positions. The
Broker home screen refreshes this view when opened and while it is visible.

Only claims marked SUBMITTED and unambiguously paired to one matching paper
**long bracket** can contribute to completed trade totals. Parent entry must
be fully filled with a valid weighted average price; child sell legs must have
unique IDs, valid prices for each positive fill, and quantity matching the
parent entry. Partial entries, partial exits, absent or duplicate orders,
unresolved claims, malformed prices or child legs, and order-ID mismatches are
not counted as closed. Review those directly in Alpaca.

A completed bracket's **gross matched fill difference** is
`sum(exit_shares * exit_avg_fill_price) - entry_shares * entry_avg_fill_price`.
This is not net after fees, full account P&L, validated win rate, or a complete
trade journal. Broker order history is bounded and other trades/cash flows may
exist outside this snapshot. Missing orders must not be interpreted as zero
P&L or automatically resubmitted. This feature makes no changes to the
paper-execution authorization flags, bracket risk controls or live-trading
permissions. The next gate requires durable fill/event history and rigorous
performance analysis before any strategy quality claim.

## Durable paper performance journal and descriptive analysis

A separate PostgreSQL table `paper_verified_bracket_journal` stores only completed,
unambiguously broker-matched EDGE paper long brackets; the original
`paper_trade_journal` remains hypothetical/manual and is never joined with
these verified broker records. Each first-observed client order ID is saved
once, with broker order ID, symbol, fully matched entry/exit quantity, average
fill prices and gross bracket difference. Duplicate captures are idempotent.
A contradictory later broker snapshot raises a reconciliation error instead
of overwriting settled journal history.

`POST /api/paper-autopilot/performance/sync` is token-authorized and reads
the existing paper brokerage and order claims; the only writes are to the
performance journal in PostgreSQL. It does **not** create, edit, or cancel
any broker order. `GET /api/paper-autopilot/performance` reads the durable
journal, reporting a bounded set of recent rows alongside cumulative descriptive
gross sample counts, win/loss/breakeven, gross win rate, average gross P&L and
gross profit factor (unavailable if no loss observation). The broker dashboard
and Apex AI evidence panel refresh when open; a separate scheduled GitHub
Actions workflow provides background collection using existing configured EDGE
secrets, if enabled. No data predating observed broker matches is guaranteed.

This is *not* net realized account P&L or risk-adjusted performance. Quotes,
fees, financing, manual interventions and transactions outside matched
brackets can be missing. The original planned risk, strategy version, full
trade timestamps and out-of-sample cohorts are not yet reliably attributable,
so R multiples, Sharpe, verified alpha, net P&L and strategy comparisons
remain unavailable. The 100-trade preliminary review threshold is an
engineering warning, never an automatic execution or live-trading approval.

## Apex evidence decision engine v2.0

Each successfully completed scheduled stock scan runs a deterministic
cross-source evaluator **after** SEC, financial, public insider, news and
Groq enrichment and **before** persisting the JSONB scan record.
Its original verdicts, source statuses, conflicting evidence, missing
data, signal-bar timestamps, historical levels, and next checks are
stored in the same scan payload. Prior results are never retroactively
recomputed or promoted to current signals.

Research outcomes are WATCH, REJECT, and PAPER_TEST_CANDIDATE, not order
instructions. Reject means that this research screen found no qualifying
setup or valid recent bar; it does not mean short or sell. Paper-test
candidate means a prospect for independent paper-only validation.
Technical confirmation, at least four measured conditions, fresh bar
evidence, positive momentum, relative volume >= 1.5x, available public
news coverage, and appropriate reported fundamentals are required for
that research label; conflicting adverse facts or unverified urgent
publisher headlines force a watch/review instead. Insiders' Form 4
transactions are public contextual evidence and must not be interpreted
as undisclosed inside information. The score is a bounded research
priority, NOT a win probability or calibrated prediction.

The authenticated GET /api/apex/brief includes the original saved stock
research verdicts plus separate conservative, calculated crypto
WATCH/REJECT descriptions (never paper-approved crypto trades).
Authenticated GET /api/apex/decision-history reports a bounded window
of saved stock verdict snapshots. It does not backfill old scans.
The Apex AI mobile page shows source coverage, contradiction and data
gap explanations, and a read-only decision history drawer. Open-ended
chat receives a bounded, allowlisted version of the saved decisions.

No new live or paper trading permissions are created. There are no broker
order writes in the research evaluator. Existing opt-in flags, broker
rechecks, order-claim safety, sizing caps and paper risk policy remain
unchanged. Historical reference prices are neither executable quotes
nor approved protective stop orders. No simulated or real profitability
is guaranteed.

Production remains a separate gate: a successful CI run does not prove
the Render backend deployed, source scanners are operating, or Alpaca
data is fresh. A scheduled dry-run returned HTTP 404 on November 19,
2026; verify its configured backend origin/deployment and inspect
successful newly-versioned stock runs before relying on the live view.
