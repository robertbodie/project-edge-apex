"""Sentinel v0: deterministic, read-only change detection for verified scan snapshots.

No trading, scheduling, news ingestion or notification delivery occurs here.
"""
from datetime import datetime, timezone

MAX_AGE_SECONDS = 3 * 3600
MIN_SCORE_DELTA = 2


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def compare_scans(previous, current, *, now=None):
    """Return meaningful, source-grounded changes without inventing predictions."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone aware")
    if not isinstance(previous, dict) or not isinstance(current, dict):
        raise ValueError("Both snapshots must be objects")
    prev_time = _timestamp(previous.get("retrieved_at"))
    curr_time = _timestamp(current.get("retrieved_at"))
    if not prev_time or not curr_time or curr_time <= prev_time:
        raise ValueError("Snapshots must have ordered, timezone-aware timestamps")
    if curr_time > now or (now - curr_time).total_seconds() > MAX_AGE_SECONDS:
        raise ValueError("Current scan is stale or future-dated")
    def assets(snapshot):
        result = {}
        for item in snapshot.get("assets", []):
            if not isinstance(item, dict) or item.get("status") != "analyzed":
                continue
            pair = item.get("pair")
            if isinstance(pair, str) and pair and pair not in result:
                result[pair] = item
        return result
    before, after = assets(previous), assets(current)
    changes = []
    for pair in sorted(before.keys() & after.keys()):
        old, new = before[pair], after[pair]
        old_score, new_score = old.get("conditions_met"), new.get("conditions_met")
        old_label, new_label = old.get("classification"), new.get("classification")
        if type(old_score) is not int or type(new_score) is not int:
            continue
        if not (0 <= old_score <= 5 and 0 <= new_score <= 5):
            continue
        delta = new_score - old_score
        changed_class = isinstance(old_label, str) and isinstance(new_label, str) and old_label != new_label
        if abs(delta) < MIN_SCORE_DELTA and not changed_class:
            continue
        changes.append({
            "pair": pair,
            "previous_conditions_met": old_score,
            "current_conditions_met": new_score,
            "score_delta": delta,
            "previous_classification": old_label,
            "current_classification": new_label,
            "reason": "classification_changed" if changed_class else "condition_score_shift",
            "interpretation": "research_change_only_not_a_trade_signal",
        })
    return {
        "previous_retrieved_at": previous["retrieved_at"],
        "current_retrieved_at": current["retrieved_at"],
        "changes": changes,
        "change_count": len(changes),
        "research_only": True,
        "trading_enabled": False,
    }
