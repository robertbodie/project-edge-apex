"""Chronological, broker-independent out-of-sample validation utilities.

Closed net R returns must be computed without lookahead and after execution costs.
This module does not manufacture trades, select strategies, or execute orders.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from typing import Iterable

from trade_validation import evaluate_closed_trades


@dataclass(frozen=True)
class WalkForwardReport:
    status: str
    training_count: int
    testing_count: int
    split_index: int
    training: dict
    testing: dict
    reasons: tuple[str, ...]

    def to_dict(self) -> dict:
        return asdict(self)


def evaluate_walk_forward(
    net_returns_r: Iterable[float],
    *,
    train_fraction: float = 0.7,
    min_train: int = 100,
    min_test: int = 30,
    max_test_drawdown_r: float = 20.0,
) -> WalkForwardReport:
    """Split chronological closed-trade outcomes into fixed train/test windows.

    This is a basic chronological holdout, not rolling reoptimization or a
    statistically independent proof of profitability.
    """
    trades = tuple(float(v) for v in net_returns_r)
    if not all(isfinite(v) for v in trades):
        raise ValueError("Returns must be finite net R values")
    if not 0.5 <= train_fraction <= 0.9:
        raise ValueError("Training fraction must be between 0.5 and 0.9")
    if min_train < 1 or min_test < 1:
        raise ValueError("Minimum sample counts must be positive")
    split = int(len(trades) * train_fraction)
    train = evaluate_closed_trades(trades[:split], min_trades=min_train)
    test = evaluate_closed_trades(
        trades[split:], min_trades=min_test,
        max_allowed_drawdown_r=max_test_drawdown_r,
    )
    reasons = []
    if train.status != "screen_pass":
        reasons.append("Training sample did not pass screening")
    if test.status != "screen_pass":
        reasons.append("Chronological holdout did not pass screening")
    if train.status == "screen_pass" and test.status == "screen_pass":
        reasons.append("Passing historical screens does not establish future profitability")
    status = "screen_pass" if train.status == test.status == "screen_pass" else (
        "insufficient_data" if train.status == "insufficient_data" or test.status == "insufficient_data"
        else "screen_fail"
    )
    return WalkForwardReport(
        status, split, len(trades) - split, split,
        asdict(train), asdict(test), tuple(reasons),
    )
