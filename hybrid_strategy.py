"""EDGE Apex v0.9.0 — read-only hybrid strategy foundation.

No brokerage calls, order execution, writes, scheduling, or AI-generated claims.
All submitted evidence is treated as unverified until a future data pipeline validates it.
"""
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/strategy", tags=["hybrid-strategy"])

PROFILE = {
    "version": "0.9.0",
    "strategy": "hybrid",
    "risk_tolerance": "aggressive",
    "allocation_targets": {"active_trading_percent": 25, "long_term_percent": 75},
    "trading_minimum_score": 80,
    "maximum_share_price": None,
    "trading_enabled": False,
    "autopilot_enabled": False,
    "read_only": True,
    "allocation_note": "Illustrative design targets, not instructions to allocate capital.",
}


class ResearchInput(BaseModel):
    symbol: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9.\-]+$")
    technical_score: Optional[int] = Field(default=None, ge=0, le=100)
    risk_category: Optional[Literal["standard", "speculative", "specialty"]] = None
    technical_data_fresh: bool = False
    # A future verified research pipeline will supply the following signals.
    fundamentals_verified: bool = False
    valuation_verified: bool = False
    news_verified: bool = False
    portfolio_verified: bool = False
    # Only meaningful when verified financial research exists; never inferred here.
    investment_score: Optional[int] = Field(default=None, ge=0, le=100)


@router.get("/profile")
async def strategy_profile():
    """Read-only strategy settings; no brokerage connectivity required."""
    return PROFILE.copy()


@router.post("/evaluate")
async def evaluate_hybrid(item: ResearchInput):
    """Evidence-gated assessment. No trades, positions, or execution advice."""
    symbol = item.symbol.upper()
    technical_ready = item.technical_score is not None and item.technical_data_fresh
    fundamentals_ready = item.fundamentals_verified and item.valuation_verified

    if not technical_ready:
        trading_status = "insufficient_evidence"
        trading_reason = "Current, validated technical evidence is required."
    elif item.technical_score < PROFILE["trading_minimum_score"]:
        trading_status = "below_threshold"
        trading_reason = "Technical score is below the configured 80/100 threshold."
    else:
        trading_status = "research_candidate"
        trading_reason = "Technical threshold met; this is not a buy recommendation."

    if not fundamentals_ready or item.investment_score is None:
        investment_status = "insufficient_evidence"
        investment_reason = "Verified fundamentals, valuation, and an investment model are required."
    else:
        # An externally supplied score is not yet independently validated.
        investment_status = "review_required"
        investment_reason = "Research inputs and investment scoring require independent verification."

    missing = []
    if not technical_ready:
        missing.append("fresh_validated_technicals")
    if not item.fundamentals_verified:
        missing.append("verified_fundamentals")
    if not item.valuation_verified:
        missing.append("verified_valuation")
    if not item.news_verified:
        missing.append("verified_news_and_catalysts")
    if not item.portfolio_verified:
        missing.append("verified_portfolio_context")
    if item.investment_score is None:
        missing.append("investment_scoring_model")

    return {
        "version": PROFILE["version"],
        "symbol": symbol,
        "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        "read_only": True,
        "trading_enabled": False,
        "autopilot_enabled": False,
        "strategy": "hybrid",
        "risk_tolerance": "aggressive",
        "allocation_targets": PROFILE["allocation_targets"],
        "risk_category": item.risk_category or "unclassified",
        "trading": {
            "score": item.technical_score,
            "minimum_score": PROFILE["trading_minimum_score"],
            "status": trading_status,
            "reason": trading_reason,
        },
        "long_term": {
            "score": item.investment_score if fundamentals_ready else None,
            "status": investment_status,
            "reason": investment_reason,
        },
        "decision": "WAIT_FOR_RESEARCH",
        "missing_evidence": missing,
        "data_provenance": "User-submitted request; not independently verified by this endpoint.",
        "note": "No order placement, database writes, or automated trading. Not a personalized buy/sell recommendation.",
        }
    
