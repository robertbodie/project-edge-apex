# Sentinel 15-minute schedulers

Two independent GitHub Actions workflows call authenticated, read-only endpoints every 15 minutes (best effort):

- Crypto (`.github/workflows/sentinel-hourly.yml`): `POST /api/sentinel/run` at UTC minutes 02, 17, 32, 47.
- Stocks (`.github/workflows/sentinel-stocks.yml`): `POST /api/sentinel/stocks/run` at UTC minutes 07, 22, 37, 52.

The five-minute stagger reduces simultaneous load. GitHub Actions scheduled runs can be delayed or skipped under load and are not strict real-time schedulers. Crypto analysis currently uses public **hourly** candles; scanning every 15 minutes does not create 15-minute market candles or independent price observations.

## One-time setup

1. Deploy the backend commit containing `sentinel_history.py` and ensure its PostgreSQL startup migration succeeds.
2. In the GitHub repository **Settings → Secrets and variables → Actions**, configure repository secrets:
   - `SENTINEL_API_URL`: public HTTPS base URL of the Render API (no trailing slash), e.g. `https://your-service.onrender.com`. Do not put a token in the URL.
   - `SENTINEL_EDGE_TOKEN`: the exact value of the Render `EDGE_APPROVAL_TOKEN` environment variable.
3. In GitHub **Actions**, choose **Sentinel crypto research scan** and **Sentinel stock discovery** and run each workflow once to verify its endpoint is reachable and the scan is stored.
4. Check `GET /api/sentinel/history` and `GET /api/sentinel/stocks/diagnostics` using your authenticated app/API client to confirm both types of scans are accumulating. Compare the latest persisted timestamps across at least two scheduled cycles; a successful PR CI run does not prove production schedules execute.

The scheduler never places trades or sends alerts. A failed scan reports a workflow failure; no fake market observation is stored. Keep the Render service awake and the database reachable or runs may fail. The workflow runs from the repository default branch only. Changing the token on Render requires updating the GitHub secret too.

**Security:** Do not commit credentials, expose tokens in screenshots, or add a public unauthenticated scan trigger. The workflow uses GitHub Actions secrets and an HTTPS request header. This is research automation, not trading automation.

## Operational verification

1. Inspect each workflow's **Actions** run history for scheduled events and successful stored run IDs.
2. Confirm crypto history grows and stock diagnostics' `recorded_at` advances after new runs. A stored scan can have zero research candidates; that is not by itself a scheduler failure.
3. Review `ai_briefs_generated`, `ai_fallback_reasons`, and `ai_http_statuses` on a newly stored stock scan before declaring Groq healthy.
4. Monitor Render load, Coinbase/Alpaca rate limits, SEC request limits, and Groq usage. If repeated 15-minute stock runs are wasteful, lower stock cadence separately.
5. Treat a missing or late scheduled run as a scheduling/availability issue to investigate, not proof that the frontend refresh is broken.

## Apex AI chat and automatic source refresh

Apex chat now uses the latest *saved* Sentinel stock and crypto scans for
market or follow-up questions, including broad queries such as "Anything
developing today for trades?" This is a read-only PostgreSQL lookup, not an
extra full provider scan for every chat prompt. Each response carries source
type and original scan timestamps. The UI checks for updated saved brief
timestamps about once per minute while Apex AI is open, without requiring the
user to press Refresh.

For explicitly requested supported crypto symbols, the backend can fetch
fresh public Coinbase hourly candles and compute relevant technical indicators.
For explicit stock symbols, Apex can request completed Alpaca IEX **daily**
candles and limited recent Alpaca News headlines. These are not real-time
tradeable quotes or comprehensive news; unavailable data is disclosed.
Requests without market data requirements can be answered by Groq as general
questions, subject to its knowledge and provider availability. Chat has no
broker-order tools.

Actual scheduled scans remain **best-effort every 15 minutes**. Faster UI
polling does not create newer market observations. The 15-minute schedules
are intentionally not changed to 5 minutes: crypto research uses hourly
completed candles, while extra scans increase Alpaca, SEC and Groq load without
guaranteed fresher evidence. GitHub Actions can skip/delay scheduled runs,
especially with hosting sleeping or provider failures; production monitoring
and timestamps are authoritative. This does NOT promise uninterrupted
24/7 real-time coverage, access to every listed symbol or always-correct
answers. General questions remain answerable when market data sources fail.

## Rolling stock discovery coverage

The scheduled stock scan now atomically reserves a monotonic directory cursor
in `public.sentinel_stock_cursor` and uses the cursor to rotate the starting
eligible-symbol directory page. After each directory pass it also rotates
*within* each page, avoiding repeated inspection of only the first ~30 symbols.
It does **not** promise that all stocks get scanned in any particular period:
each run is capped at **four directory pages, 120 snapshot symbols, 24 daily
history fetches, and a target of 12 valid daily historical analyses**.
Market data remains Alpaca IEX (partial market view). Failing scan attempts
advance the reservation so a single bad page is not retried forever; no false
completed scan is persisted. The directory can change between passes.

Every stored stock run now contains an explicit `coverage` block recording
the sampled page offsets, rotation cycle/window, directory size, snapshot
requests, history attempts, successful historical symbols and provider failures.
The authenticated `GET /api/sentinel/stocks/coverage` returns a **bounded
24-hour** summary: successful scan records, distinct directory pages sampled,
distinct symbols actually analyzed using historical bars, and last stored
scan age. It never treats snapshot requests, candidate counts, or visited
directory pages as proof of complete technical market coverage.

Apex AI's automatic persisted brief and its chat context include these
coverage facts and label stock scans older than **45 minutes** stale.
The research screen also shows a collapsible coverage line; stale saved
candidates are not shown as fresh signals. Pre-upgrade scans lack the
per-symbol sample metadata, so their coverage remains *unknown* rather than
fabricating 0 or 100 percent. Existing 15-minute GitHub Actions cadence and
credential requirements are unchanged. Validate the rotating page offset
over at least two successful production runs using GitHub Actions, the
`stocks/coverage` endpoint, and Render health before describing production
coverage as operational.

## Scheduled freshness monitor

`.github/workflows/sentinel-stock-health.yml` checks the authenticated
`/api/sentinel/stocks/coverage` endpoint twice hourly, reports latest
successful scan age, and fails GitHub Actions when scan age exceeds 45
minutes, no recent records exist, or no rotating-run metadata has been
recorded. It reads the backend only and does not launch scans, submit orders
or transfer funds. Existing Sentinel GitHub secrets are reused.

GitHub Actions runs may be late or skipped. A monitor failure is a diagnostic,
not proof of an actual broker/data outage. Configure your repository's GitHub
Actions failure notifications if you want them delivered proactively, and
review both the failed health job and Render logs. Scheduled checks alone
do not guarantee real-time availability.

## Broad-market priority discovery funnel (v1.6)

The backend now obtains the eligible active/tradable US-equity Alpaca asset
directory in **one provider request**. This is directory enumeration, not
proof that every listed stock has a timely IEX price history. The scheduled
stock research job reserves the existing atomic cursor and screens **one
contiguous rotating window of up to 400 standardized symbols per run**, with
a maximum of 10 snapshot requests in chunks of 40 (up to 3 concurrent).
With an unchanged universe, a sequence of `ceil(eligible/400)` successful
window selections spans the entire eligible directory; individual provider
responses can still be missing, delayed or incomplete.

**Prioritization is explicitly heuristic, not expected profit**: an IEX
snapshot must contain a reasonably recent timestamp, at least $5 daily
reference price, and at least 50,000 reported IEX daily shares. An optional
previous-day bar provides prior-close price movement and approximate
relative exchange volume; daily price × observed volume is a capped
turnover proxy. These bounded inputs assign a research queue priority
only. The top candidates then undergo **at most 24 full-history requests**,
and **up to 12 accepted technical assessments** using the existing 75-bar,
20-day average-volume and breakout classification gates. After the deep
technical stage, existing bounded SEC filing metadata, public Form 4
analysis, issuer-reported financials, recent news headlines and Groq
research summaries enrich only the research candidates.

The resulting persisted scan explicitly records the eligibility count,
directory window, provider snapshot requests vs received responses,
snapshot-first-stage qualifiers, history attempts vs accepted technical
analyses, and candidate/enrichment counts. The authenticated 24-hour
`/api/sentinel/stocks/coverage` adds a **distinct snapshot-responding
symbol** count and its percentage of the stable eligible directory, and
shows an unknown percentage if the eligible directory size differs across
runs. This is *observed* rolling provider response coverage, never a claim
of complete market analysis or validated forecast accuracy. The Apex AI
mobile dashboard displays a four-stage research funnel and conservative
provenance notes.

**Limitations:** Alpaca IEX is a partial exchange feed and daily volumes
may be incomplete. The ranked shortlist is not live bid/ask information,
a forecast, a promise of return, a signal approved for brokerage execution,
or proof that news and insider filings were exhaustively reviewed. The
existing 15-minute GitHub Actions schedule is best-effort; wide-screen
results depend on Render, PostgreSQL, Alpaca credentials/entitlements,
Groq and SEC availability. Background research cannot authorize a trade.
The legacy `/api/breakout/discover-liquidity` endpoint remains available
for comparison and rollback. Validate production after deployment by
inspecting GitHub Actions stored scan results and the rolling coverage endpoint.

## Stale research auto-recovery (no manual refresh)

The React-free existing Apex iPhone page polls read-only saved research. Once
authenticated, when either source is stale, it now sends a **separate**
`POST /api/sentinel/recovery` request at most once per 15 minutes in that
browser session. The route uses the existing EDGE token dependency and asks
PostgreSQL to atomically reserve a per-source 15-minute recovery cooldown.
Only a successfully reserved source gets a FastAPI post-response task that
calls the **existing research-only** Sentinel stock or Coinbase scan. The
worker re-reads source timestamps to skip unnecessary work if a scheduled
scan just finished. A research scan must return a persisted integer run ID
and explicitly report trading disabled before its recovery is recorded as
succeeded. All provider failures remain unverified and are logged without
secrets. An HTTP 200 response to recovery means **queued**, not completed.

`GET /api/sentinel/recovery/status` reports bounded read-only per-source
freshness, latest saved UTC timestamps and most recent recovery attempt
status. The public paper-only `GET /api/health` exposes a non-secret,
optional Render git commit prefix so a maintainer can verify whether the
deployment actually includes this capability. The route cannot submit,
cancel or authorize Alpaca paper or live orders.

This is a best-effort user-session rescue mechanism; it **does not**
replace GitHub Actions, run while the app and service are stopped, or
guarantee continuous real-time observations. Render may stop background
tasks if a worker restarts. Recoverable failures are retried only after
the persisted cooldown expires. Provider entitlement/timeframe limits
and source timestamps still determine evidence validity. Never treat
the queued status as a live trade signal.

### Operational deployment checks

1. Confirm the Render backend service is deployed and its public
   `/api/health` returns `research_recovery_route: true` and a
   matching `deployed_revision` when Render provides the commit ID.
2. Connect Apex on iPhone and visit the For you tab. If stock or crypto
   sources are stale, its Source Times disclosure reports if a recovery
   was queued/cooling down/unavailable. Do not use stale candidates.
3. Inspect the authenticated `/api/sentinel/recovery/status` and
   `/api/sentinel/stocks/coverage` after successful saved research.
   Verify source timestamps advance rather than trusting UI animation.
4. GitHub Actions `sentinel-stocks.yml` and `sentinel-hourly.yml`
   remain best-effort 15-minute schedules. The apparent absence of
   scheduled runs cannot be fixed solely by adding an endpoint. Verify
   Actions workflow enablement and cron delivery in GitHub settings.
5. The paper DRY RUN workflow now prefers the existing Sentinel backend
   origin/token pair, validates a paper-only health response, reports
   bad origin/auth/HTTP 404 separately, and **never authorizes an order**.
   If the old EDGE-only URL was stale, check and correct its repository
   secret. Never paste tokens into a chat or issue.
