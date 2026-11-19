"""Read-only historical breakout simulation from chronological daily OHLCV bars.

No order placement, optimization, or claims of profitable performance.
Signal at close, enter next bar open, stop wins ties when both exit levels hit.
"""
from __future__ import annotations
from math import isfinite

from technical_analysis import _atr
from walk_forward_validation import evaluate_walk_forward


def simulate_breakouts(bars, *, lookback=20, atr_period=14, max_hold=10,
                       target_r=2.0, cost_r=0.10):
    if not 5 <= lookback <= 100 or not 5 <= atr_period <= 50 or not 1 <= max_hold <= 60:
        raise ValueError("Invalid simulation windows")
    if not all(isfinite(v) for v in (target_r, cost_r)) or target_r < 1 or cost_r < 0 or cost_r > 2:
        raise ValueError("Invalid reward or cost assumptions")
    if len(bars) < max(lookback, atr_period + 1) + 2:
        return []
    timestamps = [b["timestamp"] for b in bars]
    if timestamps != sorted(timestamps) or len(set(timestamps)) != len(timestamps):
        raise ValueError("Candles must have unique ascending timestamps")
    for b in bars:
        values = [b[k] for k in ("open", "high", "low", "close", "volume")]
        if not all(isinstance(v, (int, float)) and isfinite(v) for v in values):
            raise ValueError("Invalid OHLCV")
        if min(values[:4]) <= 0 or b["volume"] < 0 or b["high"] < max(b["open"], b["close"]) or b["low"] > min(b["open"], b["close"]):
            raise ValueError("Invalid candle geometry")
    trades = []
    i = max(lookback, atr_period + 1)
    while i < len(bars) - 1:
        resistance = max(b["high"] for b in bars[i-lookback:i])
        atr = _atr(bars[:i+1], atr_period)
        if atr is None or atr <= 0 or bars[i]["close"] <= resistance:
            i += 1
            continue
        entry_index = i + 1
        entry = bars[entry_index]["open"]
        risk = 2 * atr
        stop = entry - risk
        if stop <= 0:
            i += 1
            continue
        target = entry + target_r * risk
        last = min(entry_index + max_hold - 1, len(bars)-1)
        exit_price = bars[last]["close"]
        reason = "time_exit"
        exit_index = last
        for j in range(entry_index, last + 1):
            candle = bars[j]
            # Gap fills at opening price, which can exceed planned risk.
            if candle["open"] <= stop:
                exit_price, reason, exit_index = candle["open"], "stop_gap", j
                break
            if candle["open"] >= target:
                exit_price, reason, exit_index = candle["open"], "target_gap", j
                break
            if candle["low"] <= stop:
                exit_price, reason, exit_index = stop, "stop", j
                break
            if candle["high"] >= target:
                exit_price, reason, exit_index = target, "target", j
                break
        trades.append({
            "signal_time": bars[i]["timestamp"],
            "entry_time": bars[entry_index]["timestamp"],
            "exit_time": bars[exit_index]["timestamp"],
            "entry": round(entry, 4), "exit": round(exit_price, 4),
            "stop": round(stop, 4), "target": round(target, 4),
            "net_r": round((exit_price-entry)/risk-cost_r, 6),
            "exit_reason": reason,
        })
        i = exit_index + 1  # one open position at a time; no overlapping signals
    return trades


def backtest_breakouts(bars, **kwargs):
    trades = simulate_breakouts(bars, **kwargs)
    report = evaluate_walk_forward([t["net_r"] for t in trades])
    return {
        "status": "RESEARCH_ONLY", "read_only": True, "trading_enabled": False,
        "trade_count": len(trades), "trades": trades,
        "validation": report.to_dict(),
        "assumptions": {
            "signal": "Close strictly above previous 20 highs",
            "entry": "Next daily open; one position at a time",
            "stop": "Entry minus 2 times signal-bar ATR(14)",
            "target": "Entry plus 2R",
            "max_hold_bars": 10,
            "net_cost_r_per_trade": 0.10,
            "intrabar_tie": "Stop before target",
            "caveat": "Simplified OHLC backtest; fixed R cost proxy, no spread model, corporate action adjustment, or independent validation.",
        },
    }
