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
