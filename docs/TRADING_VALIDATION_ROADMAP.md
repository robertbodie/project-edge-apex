# EDGE Apex — Trading-first roadmap

## North star
Discover and validate evidence-backed setups; paper-trade them automatically; consider approved live execution only after independent performance and safety review. No strategy guarantees profits.

## Current state
The deployed app is research-first. `app.py` explicitly sets `TRADING_ENABLED = False`, `AUTOPILOT_ENABLED = False`, and `ENTRIES_PAUSED = True`. Historical README text describes an earlier paper entry MVP; do not treat that text as proof current order submission is enabled.

## Release gates
1. **Stabilize UX and data**: fix raw-JS rendering, simplify navigation to Discover / Setup / Performance / Apex, show freshness, source and actual candle history.
2. **Define reproducible signals**: explicit entry, stop, exit, horizon, universe, fees, slippage, liquidity filters and data provenance. Avoid look-ahead and survivorship bias.
3. **Backtest and walk-forward**: separated training/test periods, parameter freeze, regime testing, transaction costs, no cherry-picked symbols. Record all candidates, including rejected trades.
4. **Paper-trade automatically**: use paper-only broker credentials, persist order state, reconcile fills, handle rejected orders, gaps, stale quotes, market closures, and partial fills. Show trade journal and realized results.
5. **Safety review**: explicit human authorization for live mode, separate live credentials and deployment, per-trade risk budget, daily loss circuit breaker, position/concentration limits, kill switch, broker-side protective orders, idempotent orders, reconciliation, audit logs, and manual rollback. No live execution without a separate approved implementation.

## Metrics
Use net closed-trade R multiples, after estimated or realized fees and slippage, for expectancy, win rate, profit factor and maximum peak-to-trough drawdown. The pure `trade_validation.py` module calculates a *screen*, not a statistical proof of an edge. Default minimum 100 closed trades is a provisional engineering threshold, not a guarantee or sufficient live-trading criterion. Add confidence intervals, out-of-sample comparisons, bootstrap sensitivity, time-weighted and dollar P&L, exposure and drawdown duration before evaluating live readiness.

## Hard restrictions
- No live broker endpoint, live keys, or real-money order submission in this phase.
- Do not equate technical-condition counts or AI ratings with expected profitability.
- Paper fills and backtests are not evidence of achievable live execution prices.
- No automated promotion from a screen pass to live trading.
