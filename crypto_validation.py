"""Exploratory, read-only crypto signal validation on completed hourly candles.

No lookahead: score only bars through signal close; enter next bar OPEN;
exit after 12 hours at the next bar OPEN. Fees/slippage are modeled both ways.
This is a small overlapping market-history sample, not proof of a trading edge.
"""
import asyncio
import datetime as dt
import logging
import math
import statistics

import httpx
from fastapi import APIRouter, HTTPException, Query

from crypto_research import GRANULARITY, PAIRS, indicators

router = APIRouter(prefix="/api/crypto", tags=["crypto-validation"])
log = logging.getLogger("edge-apex.crypto-validation")
FEE_BPS_PER_SIDE = 20
SLIPPAGE_BPS_PER_SIDE = 10
HOLD_BARS = 12
MIN_HISTORY = 100
SIGNAL_THRESHOLD = 3
MAX_CONCURRENT = 3


def validate_candles(raw, now):
    if not isinstance(raw, list):
        raise ValueError("Invalid candles")
    parsed = {}
    for item in raw:
        if not isinstance(item, list) or len(item) < 6:
            continue
        try:
            values = [float(v) for v in item[:6]]
        except (TypeError, ValueError, OverflowError):
            continue
        ts, low, high, opened, close, volume = values
        if not all(math.isfinite(v) for v in values):
            continue
        if ts < now.timestamp() - 45 * 86400 or ts > now.timestamp():
            continue
        if low <= 0 or high < low or opened <= 0 or close <= 0 or volume < 0:
            continue
        if not (low <= opened <= high and low <= close <= high):
            continue
        if int(ts) != ts or int(ts) % GRANULARITY != 0:
            continue
        if ts + GRANULARITY <= now.timestamp():
            parsed[int(ts)] = [int(ts), low, high, opened, close, volume]
    ordered = [parsed[t] for t in sorted(parsed)]
    if len(ordered) < MIN_HISTORY:
        raise ValueError("Insufficient completed candle history")
    if any(b[0] - a[0] != GRANULARITY for a, b in zip(ordered, ordered[1:])):
        raise ValueError("Incomplete hourly history")
    if now.timestamp() - (ordered[-1][0] + GRANULARITY) > 3 * GRANULARITY:
        raise ValueError("Stale historical candles")
    return ordered


def classify_market_regime(closes):
    """Trailing 72-hour regime known at signal close; descriptive only."""
    if len(closes) < 73:
        return "insufficient_history"
    first, last = closes[-73], closes[-1]
    if not (math.isfinite(first) and math.isfinite(last)) or first <= 0 or last <= 0:
        return "insufficient_history"
    change_pct = (last / first - 1) * 100
    if change_pct >= 3:
        return "bullish"
    if change_pct <= -3:
        return "bearish"
    return "sideways"


def summarize_regimes(trades):
    summary = {}
    for regime in ("bullish", "bearish", "sideways", "insufficient_history"):
        returns = [t["net_return_pct"] for t in trades if t["market_regime"] == regime]
        summary[regime] = {
            "trade_count": len(returns),
            "mean_trade_net_pct": round(statistics.mean(returns), 4) if returns else None,
            "win_rate_pct": round(100 * sum(x > 0 for x in returns) / len(returns), 2) if returns else None,
            "evidence_status": "insufficient_trades" if len(returns) < 10 else "exploratory_only",
        }
    return summary


def chronological_evaluation_partition(trades, bars, fraction=0.70):
    """Fixed 70/30 chronological diagnostic with boundary-crossing trades excluded.

    This is NOT independent out-of-sample validation: strategy parameters were
    already chosen, and no untouched holdout dataset has been established.
    """
    boundary_i = int(len(bars) * fraction)
    boundary_ts = bars[boundary_i][0]
    before = []
    after = []
    excluded = 0
    for trade in trades:
        entry = dt.datetime.fromisoformat(trade["entry_time"]).timestamp()
        exit_at = dt.datetime.fromisoformat(trade["exit_time"]).timestamp()
        if exit_at <= boundary_ts:
            before.append(trade["net_return_pct"])
        elif entry >= boundary_ts:
            after.append(trade["net_return_pct"])
        else:
            excluded += 1

    def stats(returns):
        return {
            "trade_count": len(returns),
            "mean_trade_net_pct": round(statistics.mean(returns), 4) if returns else None,
            "win_rate_pct": round(100 * sum(x > 0 for x in returns) / len(returns), 2) if returns else None,
            "evidence_status": "insufficient_trades" if len(returns) < 10 else "exploratory_only",
        }

    return {
        "boundary_time": dt.datetime.fromtimestamp(boundary_ts, dt.timezone.utc).isoformat(),
        "training_fraction_label": "earlier_70_percent_no_training_performed",
        "evaluation_fraction_label": "later_30_percent_not_independent",
        "earlier_period": stats(before),
        "later_period": stats(after),
        "excluded_boundary_crossing_trades": excluded,
        "independent_holdout": False,
        "parameters_fitted_on_earlier_period": False,
        "conclusion": "Chronological partition is descriptive only; no model fitting or independent untouched holdout.",
    }


def backtest(raw, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    bars = validate_candles(raw, now)
    trades = []
    cursor = 50
    # Signal on completed candle i; enter at i+1 OPEN, exit at i+1+HOLD_BARS OPEN.
    # Only completed candles are used, even for the exit price.
    while cursor + HOLD_BARS + 1 < len(bars):
        signal_end = cursor
        signal_now = dt.datetime.fromtimestamp(bars[signal_end][0] + GRANULARITY, dt.timezone.utc)
        features = indicators(bars[:signal_end + 1], now=signal_now)
        if features["conditions_met"] >= SIGNAL_THRESHOLD:
            entry_i = signal_end + 1
            exit_i = entry_i + HOLD_BARS
            entry = bars[entry_i][3]
            exit_price = bars[exit_i][3]
            gross = (exit_price / entry - 1) * 100
            cost = (FEE_BPS_PER_SIDE + SLIPPAGE_BPS_PER_SIDE) * 2 / 100
            net = ((exit_price * (1 - (FEE_BPS_PER_SIDE + SLIPPAGE_BPS_PER_SIDE) / 10000)) /
                   (entry * (1 + (FEE_BPS_PER_SIDE + SLIPPAGE_BPS_PER_SIDE) / 10000)) - 1) * 100
            regime = classify_market_regime([bar[4] for bar in bars[:signal_end + 1]])
            trades.append({
                "market_regime": regime,
                "signal_time": signal_now.isoformat(),
                "entry_time": dt.datetime.fromtimestamp(bars[entry_i][0], dt.timezone.utc).isoformat(),
                "exit_time": dt.datetime.fromtimestamp(bars[exit_i][0], dt.timezone.utc).isoformat(),
                "conditions_met": features["conditions_met"],
                "gross_return_pct": round(gross, 4),
                "net_return_pct": round(net, 4),
            })
            cursor = exit_i
        else:
            cursor += 1
    returns = [t["net_return_pct"] for t in trades]
    # This is a sequential trade-only equity curve, NOT a mark-to-market
    # portfolio drawdown: time between trades is excluded.
    equity = 1.0
    peak = 1.0
    max_trade_drawdown = 0.0
    for trade in trades:
        equity *= 1 + trade["net_return_pct"] / 100
        peak = max(peak, equity)
        max_trade_drawdown = max(max_trade_drawdown, (peak - equity) / peak * 100)
    split_time = bars[len(bars) // 2][0]
    early = [t["net_return_pct"] for t in trades if dt.datetime.fromisoformat(t["signal_time"]).timestamp() < split_time]
    late = [t["net_return_pct"] for t in trades if dt.datetime.fromisoformat(t["signal_time"]).timestamp() >= split_time]
    # A chronological split is diagnostic only; parameters were not trained
    # on the first half and the second half is not an independent holdout.
    split_diagnostic = {
        "first_half": {"trade_count": len(early), "mean_net_pct": round(statistics.mean(early), 4) if early else None},
        "second_half": {"trade_count": len(late), "mean_net_pct": round(statistics.mean(late), 4) if late else None},
    }
    # Buy-and-hold across identical observation window, with the same round-trip costs.
    start = bars[51][3]
    end = bars[-1][4]
    rate = (FEE_BPS_PER_SIDE + SLIPPAGE_BPS_PER_SIDE) / 10000
    hold_net = ((end * (1 - rate)) / (start * (1 + rate)) - 1) * 100
    return {
        "history_bars": len(bars),
        "first_candle": dt.datetime.fromtimestamp(bars[0][0], dt.timezone.utc).isoformat(),
        "last_candle": dt.datetime.fromtimestamp(bars[-1][0], dt.timezone.utc).isoformat(),
        "signal_threshold": SIGNAL_THRESHOLD,
        "holding_hours": HOLD_BARS,
        "fee_bps_per_side": FEE_BPS_PER_SIDE,
        "slippage_bps_per_side": SLIPPAGE_BPS_PER_SIDE,
        "trade_count": len(trades),
        "win_rate_pct": round(100 * sum(x > 0 for x in returns) / len(returns), 2) if returns else None,
        "mean_trade_net_pct": round(statistics.mean(returns), 4) if returns else None,
        "median_trade_net_pct": round(statistics.median(returns), 4) if returns else None,
        "compounded_trade_net_pct": round((math.prod(1 + x / 100 for x in returns) - 1) * 100, 4) if returns else None,
        "buy_hold_net_pct": round(hold_net, 4),
        "max_trade_only_drawdown_pct": round(max_trade_drawdown, 4) if trades else None,
        "trade_exposure_hours": len(trades) * HOLD_BARS,
        "chronological_split_diagnostic": split_diagnostic,
        "chronological_evaluation_partition": chronological_evaluation_partition(trades, bars),
        "evidence_status": "insufficient_trades" if len(trades) < 10 else "exploratory_only",
        "market_regime_method": "Trailing 72h close return at signal time: bullish >= +3%, bearish <= -3%, otherwise sideways; insufficient history unclassified",
        "market_regime_summary": summarize_regimes(trades),
        "trades": trades,
        "limitations": "Exploratory ~300-hour maximum public sample; no out-of-sample holdout, funding, spread dynamics, liquidity capacity, or statistical significance. Strategy is not validated. Trade-only drawdown excludes idle time; buy-and-hold uses a different exposure window. Chronological halves and the 70/30 partition are NOT independent out-of-sample tests. Regime groups are descriptive, small-sample, and not predictive.",
    }


@router.get("/validate")
async def validate():
    now = dt.datetime.now(dt.timezone.utc)
    limiter = asyncio.Semaphore(MAX_CONCURRENT)
    async with httpx.AsyncClient(timeout=18.0, headers={
        "Accept": "application/json", "User-Agent": "EDGE-Apex-Research/0.6"
    }) as client:
        async def one(pair):
            try:
                async with limiter:
                    response = await client.get(
                        "https://api.exchange.coinbase.com/products/" + pair + "/candles",
                        params={"granularity": GRANULARITY},
                    )
                response.raise_for_status()
                return {"pair": pair, "status": "analyzed", **backtest(response.json(), now)}
            except (httpx.HTTPError, ValueError, TypeError, OverflowError) as exc:
                log.warning("Crypto validation unavailable for %s: %s", pair, type(exc).__name__)
                return {"pair": pair, "status": "unavailable", "reason": "Missing, stale, or invalid historical candles"}
        results = await asyncio.gather(*(one(pair) for pair in PAIRS))
    analyzed = sum(x["status"] == "analyzed" for x in results)
    if analyzed == 0:
        raise HTTPException(503, "No valid recent historical data available")
    return {
        "retrieved_at": now.isoformat(),
        "provider": "Coinbase Exchange public API",
        "source": "public_hourly_candles_not_portfolio",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "analyzed_count": analyzed,
        "requested_count": len(PAIRS),
        "assets": results,
        "conclusion": "Exploratory historical diagnostics only; no validated predictive or trading edge.",
    }


# Coinbase Exchange returns at most 300 hourly bars per request. Request bounded,
# nonoverlapping 250-hour windows and reject incomplete results rather than
# fabricating missing candles. The extended endpoint is single-asset to limit
# public API load and avoid 10x fanout across 30-day requests.
PAGE_BARS = 250
EXTENDED_DAYS = 30


def history_windows(now, days=EXTENDED_DAYS):
    if days not in (7, 14, 30):
        raise ValueError("Unsupported history duration")
    end = int(now.timestamp()) // GRANULARITY * GRANULARITY
    start = end - days * 86400
    windows = []
    while start < end:
        stop = min(start + PAGE_BARS * GRANULARITY, end)
        windows.append((start, stop))
        start = stop
    return windows


async def fetch_extended_history(client, pair, now, days=EXTENDED_DAYS):
    if pair not in PAIRS:
        raise ValueError("Unsupported asset")
    windows = history_windows(now, days)
    merged = {}
    for start, end in windows:
        response = await client.get(
            "https://api.exchange.coinbase.com/products/" + pair + "/candles",
            params={
                "granularity": GRANULARITY,
                "start": dt.datetime.fromtimestamp(start, dt.timezone.utc).isoformat(),
                "end": dt.datetime.fromtimestamp(end, dt.timezone.utc).isoformat(),
            },
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, list):
            raise ValueError("Invalid historical response")
        for bar in data:
            if not isinstance(bar, list) or len(bar) < 6:
                continue
            try:
                timestamp = float(bar[0])
            except (ValueError, TypeError, OverflowError):
                continue
            if math.isfinite(timestamp) and int(timestamp) == timestamp and int(timestamp) % GRANULARITY == 0 and start <= timestamp < end:
                key = int(timestamp)
                if key in merged and merged[key] != bar:
                    raise ValueError("Conflicting duplicate candle")
                merged[key] = bar
    # Enforce full requested coverage; do not silently accept truncated pages.
    expected = sum((end - start) // GRANULARITY for start, end in windows)
    if len(merged) != expected:
        raise ValueError("Incomplete requested historical window")
    # No candle interpolation or duplicate overwriting.
    return [merged[key] for key in sorted(merged)]


@router.get("/validate/extended")
async def validate_extended(
    pair: str = Query(default="BTC-USD"),
    days: int = Query(default=30, ge=7, le=30),
):
    if pair not in PAIRS or days not in (7, 14, 30):
        raise HTTPException(422, "Choose a supported pair and 7, 14, or 30 days")
    now = dt.datetime.now(dt.timezone.utc)
    try:
        async with httpx.AsyncClient(timeout=20.0, headers={
            "Accept": "application/json", "User-Agent": "EDGE-Apex-Research/0.7"
        }) as client:
            raw = await fetch_extended_history(client, pair, now, days)
        result = backtest(raw, now)
    except (httpx.HTTPError, ValueError, TypeError, OverflowError) as exc:
        log.warning("Extended history unavailable for %s: %s", pair, type(exc).__name__)
        raise HTTPException(503, "Extended historical data unavailable or incomplete") from None
    return {
        "pair": pair,
        "days_requested": days,
        "pages_requested": len(history_windows(now, days)),
        "provider": "Coinbase Exchange public API",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "conclusion": "A longer in-sample history is not independent out-of-sample validation.",
        **result,
    }
