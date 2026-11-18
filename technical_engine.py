"""EDGE Apex v2.0: deterministic, read-only technical indicator extensions.

Inputs are chronological validated OHLCV bars. No network access, predictions,
orders, or account access. Uses completed candles supplied by the caller.
"""
import math

from technical_analysis import analyze_bars


def ema_series(values, period):
    if period < 1 or len(values) < period:
        return []
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
        raise ValueError("Non-finite series")
    alpha = 2 / (period + 1)
    result = [sum(values[:period]) / period]
    for value in values[period:]:
        result.append(alpha * value + (1 - alpha) * result[-1])
    return result


def macd(closes):
    """MACD(12,26,9), seeded using SMA; requires at least 34 closes."""
    fast = ema_series(closes, 12)
    slow = ema_series(closes, 26)
    if not slow:
        return None
    # fast[14] corresponds to the 26th input observation.
    line = [fast[i + 14] - slow[i] for i in range(len(slow))]
    signal = ema_series(line, 9)
    if not signal:
        return None
    return {
        "macd": round(line[-1], 6),
        "signal": round(signal[-1], 6),
        "histogram": round(line[-1] - signal[-1], 6),
    }


def analyze_technical_bars(bars):
    """Validated summary with indicators; no buy/sell recommendation."""
    base = analyze_bars(bars)
    closes = [bar["close"] for bar in bars]
    ema12 = ema_series(closes, 12)[-1]
    ema26 = ema_series(closes, 26)[-1]
    current = closes[-1]
    base.update({
        "ema12": round(ema12, 4),
        "ema26": round(ema26, 4),
        "macd_12_26_9": macd(closes),
        "ema_trend": "bullish" if current > ema12 > ema26 else (
            "bearish" if current < ema12 < ema26 else "mixed"
        ),
        "indicator_method": "SMA-seeded EMA; MACD(12,26,9); Wilder RSI/ATR from existing engine",
        "research_only": True,
        "trading_enabled": False,
    })
    return base
