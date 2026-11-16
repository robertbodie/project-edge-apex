# Project EDGE Apex — Alpaca PAPER ONLY MVP

This is a functional, experimental paper-trading backend and mobile web dashboard. **It is not production-safe or validated for real money.** Live Alpaca API URLs are absent from code. No real-money capability.

## Features
- Authenticated, explicit user-approved paper entry; Alpaca bracket entry with initial broker-side stop and 4R take-profit.
- 0.5% equity risk budget per trade; 20% maximum notional equity allocation per position; max 3 broker positions; 2% day-over-day equity circuit breaker for **new entries**.
- 14-bar daily ATR, 2×ATR stop; broker stop tightened as price peaks rise; maximum 5 weekday holding days; automatic time-exit close after bracket exits are confirmed canceled.
- SQLite order/trade/event persistence; 30-second broker reconciliation; pause/resume new entries; mobile dashboard.

## Run locally or on a persistent cloud host
1. Create Alpaca **paper** API credentials in Alpaca dashboard.
2. Copy `.env.example` to `.env`, fill the three secrets. **Never upload `.env` to GitHub**. Set the variables in your cloud host's secrets manager.
3. Python 3.11+: `pip install -r requirements.txt`
4. Export environment variables from `.env` using your shell or cloud secret manager. For local bash: `set -a; source .env; set +a`.
5. Run `uvicorn app:app --host 0.0.0.0 --port 8000` and open the URL on your phone.
6. Enter EDGE approval token in dashboard; click **Check account**, then approve a paper buy.

**Hosting:** A static Netlify deployment alone cannot run this backend. Use a persistent Python host with HTTPS and a single worker. Free hosts may sleep or restart. Do not rely on unattended exits on a sleeping/free server.

## Important safety/engineering gaps before relying on this unattended
- **Critical:** Current bracket stop replacement logic is best-effort; it must be tested with actual paper order states. Reconciliation currently fetches recent 100 orders and can miss older orders; switch to direct order-ID fetch and query-by-client-order-ID.
- **Critical:** A canceled/rejected/missing stop causes a logged critical alert and pauses entries, but does not automatically recreate a stop. Human intervention is needed.
- **Critical:** The 5-day holding timer counts weekdays, not actual exchange sessions or market holidays. Implement Alpaca market calendar.
- **Critical:** When canceling bracket exits for time close, there is a temporary unprotected interval. Implement a tested atomic/supervised transition; never assume zero gap risk.
- **Critical:** Unknown entry submission status must be reconciled before resubmitting. A successful network request is not proof of fill.
- The system does not yet check whether the market is open before a new market order, track intraday P&L using realized/unrealized trades, or maintain accurate risk budgets across all correlated positions.
- The monitor is polling-based, not event-stream based. Add Alpaca trade updates and robust state-machine transitions; validate partial fills and replace-pending states.
- Stop orders can slip. Free IEX quotes may not match consolidated exchange prices. No guarantee of exits at any exact price.
- Protect the dashboard with HTTPS and authentication at your hosting layer; approval token is a prototype measure, not full user authentication.
- Do not run multiple app workers: each would run a competing reconciliation loop. Implement distributed locking before scaling.
- The adaptive algorithm is an **untested heuristic**, not a proven profitable strategy. Add walk-forward backtests, slippage models, and paper-trading observation before relying on it.

## API
`GET /api/health`, `GET /api/status` (public: contains demo trades; secure deployment before real use), `GET /api/account` (token), `POST /api/entry` body `{"symbol":"AAPL","confirm":true}` (token), `POST /api/pause`, `/api/resume`, `/api/reconcile` (token).

## Security
The API hardcodes `https://paper-api.alpaca.markets` for trading, never accepts a trading base URL from the client or environment. Do not store keys in HTML, mobile app, or git. `.gitignore` excludes secrets and SQLite files.
