"""EDGE Apex v1.3.0 — read-only Opportunity Radar.

Ranks the already-analyzed results of a single bounded /api/scanner/discover
page. This is NOT a market-wide scan, investment recommendation, or AI report.
No orders, database writes, schedules, or external calls beyond discover().
"""
from __future__ import annotations

import math
from fastapi import APIRouter, Query
from batch_scanner import discover

router = APIRouter(prefix="/api/radar", tags=["opportunity-radar"])
VERSION = "1.3.0"


def _finite_score(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 100 else None


def _rank_scanner_output(scan, minimum_score=80, include_speculative=False):
    """Pure transformation: never invents a setup or upgrades a heuristic to advice."""
    candidates = []
    exclusions = {"below_threshold": 0, "provisional_risk": 0, "invalid_score": 0}
    for item in scan.get("all_analyzed", []):
        if not isinstance(item, dict) or item.get("status") != "analyzed":
            continue
        score = _finite_score(item.get("best_score"))
        if score is None:
            exclusions["invalid_score"] += 1
            continue
        if score < minimum_score:
            exclusions["below_threshold"] += 1
            continue
        risk = item.get("risk_category", "unknown")
        if risk != "standard" and not include_speculative:
            exclusions["provisional_risk"] += 1
            continue
        symbol = item.get("symbol")
        if not isinstance(symbol, str) or not symbol:
            continue
        flags = item.get("risk_flags") or []
        strategy = item.get("best_strategy")
        candidates.append({
            "symbol": symbol,
            "asset_name": item.get("asset_name", ""),
            "exchange": item.get("exchange"),
            "screening_status": "RESEARCH_CANDIDATE",
            "action": "REVIEW_ONLY",
            "signal": "WATCH_FOR_CONFIRMATION",
            "heuristic_score": score,
            "score_is_probability": False,
            "best_strategy": strategy,
            "scanner_qualified": bool(item.get("qualified", False)),
            "latest_close": item.get("latest_close"),
            "latest_bar": item.get("latest_bar"),
            "bars_analyzed": item.get("bars_analyzed"),
            "risk_category": risk,
            "risk_flags": flags,
            "risk_assessment": "provisional",
            "liquidity_verified": False,
            "spread_verified": False,
            "reasons_to_review": [
                f"Scanner heuristic score {score:g} meets screening threshold {minimum_score}.",
                f"Highest-ranked technical strategy: {strategy or 'unspecified'}.",
            ],
            "evidence_gaps": [
                "IEX coverage is partial and not consolidated",
                "No independently verified spread or liquidity assessment",
                "No independently corroborated fundamentals, catalysts, or fair-value assessment",
                "No validated forward-return or win-rate estimate",
            ],
            "recommendation_eligible": False,
        })
    candidates.sort(key=lambda x: (-x["heuristic_score"], x["symbol"]))
    return candidates, exclusions


@router.get("/opportunities")
async def opportunities(
    universe_offset: int = Query(0, ge=0),
    universe_limit: int = Query(100, ge=1, le=200),
    candidates: int = Query(10, ge=1, le=10),
    minimum_score: int = Query(80, ge=80, le=100),
    include_speculative: bool = Query(False),
):
    """Screen one alphabetical universe slice; rank only scanned candidates."""
    scan = await discover(
        universe_offset=universe_offset,
        universe_limit=universe_limit,
        candidates=candidates,
        minimum_score=minimum_score,
    )
    ranked, exclusions = _rank_scanner_output(scan, minimum_score, include_speculative)
    return {
        "version": VERSION,
        "status": "EXPERIMENTAL_SCREENING_ONLY",
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "recommendation_eligible": False,
        "market": "us_equity",
        "source": "batch_scanner.discover",
        "discovery_method": scan.get("discovery_method"),
        "universe_offset": scan.get("universe_offset"),
        "universe_limit": scan.get("universe_limit"),
        "universe_page_size": scan.get("universe_page_size"),
        "total_eligible": scan.get("total_eligible"),
        "next_universe_offset": scan.get("next_universe_offset"),
        "snapshot_coverage": scan.get("snapshot_coverage"),
        "snapshot_request_failures": scan.get("snapshot_request_failures"),
        "candidates_requested": candidates,
        "candidates_scanned": scan.get("selected"),
        "candidates_analyzed": scan.get("analyzed"),
        "scan_failures": scan.get("failures", []),
        "minimum_heuristic_score": minimum_score,
        "include_speculative": include_speculative,
        "ranked_count": len(ranked),
        "ranked_opportunities": ranked,
        "exclusions": exclusions,
        "coverage_note": (
            "Only the requested alphabetical universe page is considered; "
            "up to 10 highest IEX-snapshot-activity symbols are technically scanned. "
            "An empty result does not mean the market has no opportunities. "
            "Scores are unvalidated heuristics, not probabilities or buy/sell signals."
        ),
        "next_step": "Manually review candidates with /api/research/analyst/ai?symbol=SYMBOL; AI reports remain unverified.",
    }
