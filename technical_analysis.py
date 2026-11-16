
"""EDGE Apex v0.8B.3 — Read-only technical indicators.

Pure calculations. No API calls, trading, or database writes.
"""
import math


def _sma(values, period):
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def _rsi(closes, period=14):
    if len(closes) <= period:
        return None

    changes = [
        closes[i] - closes[i - 1]
        for i in range(1, len(closes))
    ]

    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period
        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def _atr(bars, period=14):
    if len(bars) <= period:
        return None

    true_ranges = []

    for i in range(1, len(bars)):
        high = bars[i]["high"]
        low = bars[i]["low"]
        previous_close = bars[i - 1]["close"]

        true_ranges.append(max(
            high - low,
            abs(high - previous_close),
            abs(low - previous_close),
        ))

    atr = sum(true_ranges[:period]) / period

    for value in true_ranges[period:]:
        atr = (atr * (period - 1) + value) / period

    return atr


def analyze_bars(bars):
    if len(bars) < 51:
        raise ValueError(
            "At least 51 historical candles required"
        )

    timestamps = [bar["timestamp"] for bar in bars]
    if timestamps != sorted(timestamps):
        raise ValueError(
            "Candles must be chronologically ordered"
        )
    if len(set(timestamps)) != len(timestamps):
        raise ValueError("Duplicate candle timestamps")

    for bar in bars:
        values = [
            bar["open"], bar["high"], bar["low"],
            bar["close"], bar["volume"]
        ]
        if not all(
            isinstance(v, (int, float))
            and math.isfinite(v)
            for v in values
        ):
            raise ValueError("Invalid candle values")
        if (
            min(values[:4]) <= 0
            or values[4] < 0
            or bar["high"] < max(
                bar["open"], bar["close"]
            )
            or bar["low"] > min(
                bar["open"], bar["close"]
            )
        ):
            raise ValueError("Invalid OHLCV candle")

    closes = [bar["close"] for bar in bars]
    volumes = [bar["volume"] for bar in bars]

    latest = bars[-1]
    previous_20 = bars[-21:-1]

    sma20 = _sma(closes, 20)
    sma50 = _sma(closes, 50)
    rsi14 = _rsi(closes)
    atr14 = _atr(bars)

    average_volume = sum(
        volumes[-21:-1]
    ) / 20

    relative_volume = (
        latest["volume"] / average_volume
        if average_volume > 0 else None
    )

    prior_high = max(
        bar["high"] for bar in previous_20
    )

    prior_low = min(
        bar["low"] for bar in previous_20
    )

    momentum_20 = (
        (closes[-1] / closes[-21] - 1) * 100
    )

    return {
        "latest_timestamp": latest["timestamp"],
        "latest_close": round(closes[-1], 4),
        "sma20": round(sma20, 4),
        "sma50": round(sma50, 4),
        "rsi14": round(rsi14, 2),
        "atr14": round(atr14, 4),
        "atr_percent": round(
            atr14 / closes[-1] * 100, 2
        ),
        "relative_volume": (
            round(relative_volume, 2)
            if relative_volume is not None else None
        ),
        "momentum_20_percent": round(
            momentum_20, 2
        ),
        "breakout_20": (
            latest["close"] > prior_high
        ),
        "breakdown_20": (
            latest["close"] < prior_low
        ),
        "above_sma20": closes[-1] > sma20,
        "above_sma50": closes[-1] > sma50,
        "trend_bullish": (
            closes[-1] > sma20 > sma50
        ),
        "bars_analyzed": len(bars),
        "note": (
            "Technical indicators only. "
            "Not an investment recommendation."
        ),
    }
