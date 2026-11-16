
"""EDGE Apex v0.8B.4 — Explainable opportunity scoring.

Scores technical setups across four strategies.
Pure calculations: no network, orders, database writes, or AI calls.

Scores are screening heuristics, NOT win probabilities.
"""

import math

MINIMUM_SCORE = 80

STRATEGIES = (
    "trend_continuation",
    "breakout",
    "pullback",
    "reversal",
)


def _valid_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def score_opportunities(indicators):
    """Evaluate technical indicators for bullish setups."""

    required = (
        "latest_close",
        "sma20",
        "sma50",
        "rsi14",
        "atr_percent",
        "relative_volume",
        "momentum_20_percent",
        "breakout_20",
        "breakdown_20",
        "above_sma20",
        "above_sma50",
        "trend_bullish",
        "bars_analyzed",
        "latest_timestamp",
    )

    missing = [
        key for key in required
        if key not in indicators
    ]

    if missing:
        raise ValueError(
            "Missing indicators: " + ", ".join(missing)
        )

    if indicators["bars_analyzed"] < 51:
        raise ValueError("Insufficient candle history")

    for key in (
        "latest_close", "sma20", "sma50",
        "rsi14", "atr_percent",
        "momentum_20_percent",
    ):
        if not _valid_number(indicators[key]):
            raise ValueError("Invalid indicator: " + key)

    price = indicators["latest_close"]
    sma20 = indicators["sma20"]
    sma50 = indicators["sma50"]
    rsi = indicators["rsi14"]
    atr_pct = indicators["atr_percent"]
    momentum = indicators["momentum_20_percent"]
    rvol = indicators["relative_volume"]

    if (
        min(price, sma20, sma50) <= 0
        or not 0 <= rsi <= 100
        or atr_pct < 0
    ):
        raise ValueError("Indicators outside valid ranges")

    if rvol is not None and (
        not _valid_number(rvol) or rvol < 0
    ):
        raise ValueError("Invalid relative volume")

    for key in (
        "breakout_20", "breakdown_20",
        "above_sma20", "above_sma50",
        "trend_bullish",
    ):
        if not isinstance(indicators[key], bool):
            raise ValueError("Invalid flag: " + key)

    # Score each strategy independently.
    results = []

    def evaluate(name, checks, warnings):
        score = sum(points for condition, points, _ in checks
                    if condition)
        evidence = [
            explanation for condition, _, explanation in checks
            if condition
        ]

        results.append({
            "strategy": name,
            "score": min(100, score),
            "qualified": score >= MINIMUM_SCORE,
            "evidence": evidence,
            "warnings": list(warnings),
        })

    shared_warnings = []

    if rvol is None:
        shared_warnings.append(
            "Relative volume unavailable"
        )

    if atr_pct > 10:
        shared_warnings.append(
            "High daily volatility; elevated price risk"
        )

    shared_warnings.append(
        "IEX volume represents partial market coverage"
    )

    evaluate(
        "trend_continuation",
        [
            (indicators["trend_bullish"], 30,
             "Price above SMA20 above SMA50"),
            (momentum > 5, 20,
             "20-day momentum above 5%"),
            (50 <= rsi <= 70, 20,
             "RSI supports bullish momentum"),
            (rvol is not None and rvol >= 1.2, 15,
             "Above-average IEX volume"),
            (1 <= atr_pct <= 6, 15,
             "Moderate daily volatility"),
        ],
        shared_warnings,
    )

    evaluate(
        "breakout",
        [
            (indicators["breakout_20"], 35,
             "Close above prior 20-day high"),
            (indicators["above_sma50"], 15,
             "Price above SMA50"),
            (momentum > 3, 15,
             "Positive 20-day momentum"),
            (rvol is not None and rvol >= 1.5, 20,
             "Strong IEX relative volume"),
            (45 <= rsi <= 75, 15,
             "RSI supports breakout"),
        ],
        shared_warnings,
    )

    evaluate(
        "pullback",
        [
            (sma20 > sma50, 25,
             "Medium-term trend structure positive"),
            (price >= sma50, 20,
             "Price holding above SMA50"),
            (price <= sma20 * 1.03, 20,
             "Price near SMA20"),
            (35 <= rsi <= 55, 20,
             "RSI in pullback recovery range"),
            (atr_pct <= 6, 15,
             "Volatility within pullback range"),
        ],
        shared_warnings,
    )

    evaluate(
        "reversal",
        [
            (rsi < 35, 30,
             "RSI indicates oversold conditions"),
            (momentum < -5, 20,
             "Significant recent decline"),
            (not indicators["breakdown_20"], 15,
             "No fresh 20-day closing breakdown"),
            (rvol is not None and rvol >= 1.2, 15,
             "Elevated IEX trading activity"),
            (atr_pct <= 8, 20,
             "Volatility within reversal range"),
        ],
        shared_warnings,
    )

    results.sort(
        key=lambda item: item["score"],
        reverse=True,
    )

    qualified = [
        item for item in results if item["qualified"]
    ]

    return {
        "minimum_score": MINIMUM_SCORE,
        "best_strategy": results[0]["strategy"],
        "best_score": results[0]["score"],
        "qualified": bool(qualified),
        "qualified_strategies": qualified,
        "all_strategies": results,
        "scoring_method": "rule_based_v1",
        "note": (
            "Scores measure heuristic setup alignment, "
            "not probability of profit. "
            "No trading recommendations or execution."
        ),
    }
