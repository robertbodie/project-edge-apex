"""EDGE Apex v1.3.5 — bounded, read-only Opportunity Radar with optional AI research.

Uses existing scanner and analyst functions directly. No orders, DB writes,
scheduling, or trade recommendations. Router must remain token-protected in app.py.
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from fastapi import APIRouter, Query
from batch_scanner import discover
from research_narratives import research_narrative, build_analyst_report
from edge_ai_analyst import generate_ai_report

router = APIRouter(prefix="/api/radar", tags=["opportunity-radar"])
VERSION = "1.3.5"
_SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,14}$")
_SECTIONS = (
    "executive_summary", "bull_thesis", "bear_thesis", "valuation_discussion",
    "technical_discussion", "catalyst_discussion", "what_would_change_the_assessment",
)


def _finite_score(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 100 else None


def _rank_scanner_output(scan, minimum_score=80, include_speculative=False):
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
        if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
            continue
        flags = item.get("risk_flags") or []
        strategy = item.get("best_strategy")
        candidates.append({
            "symbol": symbol, "asset_name": item.get("asset_name", ""),
            "exchange": item.get("exchange"),
            "screening_status": "RESEARCH_CANDIDATE", "action": "REVIEW_ONLY",
            "signal": "WATCH_FOR_CONFIRMATION", "heuristic_score": score,
            "score_is_probability": False, "best_strategy": strategy,
            "scanner_qualified": bool(item.get("qualified", False)),
            "latest_close": item.get("latest_close"), "latest_bar": item.get("latest_bar"),
            "bars_analyzed": item.get("bars_analyzed"),
            "risk_category": risk, "risk_flags": flags,
            "risk_assessment": "provisional", "liquidity_verified": False,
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


def _safe_section(report, name):
    section = report.get(name)
    if not isinstance(section, dict):
        return None
    content = section.get("text")
    if not isinstance(content, str):
        return None
    paths = section.get("evidence_paths")
    return {"text": content[:1800], "evidence_paths": paths[:8] if isinstance(paths, list) else []}



def _safe_provider_attempts(attempts):
    """Expose bounded failure codes so AI fallback can be diagnosed safely."""
    if not isinstance(attempts, list):
        return []
    safe = []
    for attempt in attempts[:2]:
        if not isinstance(attempt, dict):
            continue
        provider = attempt.get("provider")
        status = attempt.get("status")
        if provider not in ("groq", "gemini") or not isinstance(status, str):
            continue
        # The analyst uses fixed diagnostic strings and field/rule identifiers.
        # Reject anything that might contain provider output or secrets.
        if len(status) > 120 or not re.fullmatch(r"[A-Za-z0-9_:.-]+", status):
            status = "DIAGNOSTIC_REDACTED"
        safe.append({"provider": provider, "status": status})
    return safe

async def _research_one(candidate):
    """Fail independently per symbol; do not let one issuer stop the radar."""
    symbol = candidate["symbol"]
    started = time.perf_counter()
    try:
        # Same internal composition as /api/research/analyst/ai, avoiding a
        # self-HTTP call and avoiding duplicated SEC/valuation retrieval.
        snapshot = await research_narrative(symbol=symbol)
        baseline = build_analyst_report(snapshot)
        ai = await generate_ai_report(baseline)
        if not isinstance(ai, dict):
            raise ValueError("Invalid AI report structure")
        # Provider output remains explicitly unverified; never promote to a
        # buy/sell/hold signal regardless of AI-generated wording.
        raw_sections = ai.get("sections")
        if ai.get("ai_model_used") is True and not isinstance(raw_sections, dict):
            raise ValueError("AI report missing sections")
        source_sections = raw_sections if isinstance(raw_sections, dict) else {}
        report = {key: _safe_section(source_sections, key) for key in _SECTIONS}
        if ai.get("ai_model_used") is True and any(report[key] is None for key in _SECTIONS):
            raise ValueError("AI report contains incomplete sections")
        return {
            "symbol": symbol,
            "status": "GENERATED_UNVERIFIED" if ai.get("ai_model_used") is True else "DETERMINISTIC_FALLBACK",
            "ai_model_used": ai.get("ai_model_used") is True,
            "provider": ai.get("provider"),
            "model": ai.get("model"),
            "report_status": ai.get("status"),
            # Only predefined diagnostic codes, never provider response bodies,
            # generated text, tokens, headers or raw issuer evidence.
            "provider_attempts": _safe_provider_attempts(ai.get("provider_attempts")),
            "sections": report,
            "evidence_quality": baseline.get("evidence_quality"),
            "research_decision": "WAIT_FOR_RESEARCH",
            "recommendation_eligible": False,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        }
    except Exception:
        # Avoid leaking provider errors, API keys or untrusted filing text.
        return {"symbol": symbol, "status": "RESEARCH_UNAVAILABLE",
                "ai_model_used": False, "recommendation_eligible": False,
                "research_decision": "WAIT_FOR_RESEARCH",
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}


@router.get("/opportunities")
async def opportunities(
    universe_offset: int = Query(0, ge=0),
    universe_limit: int = Query(100, ge=1, le=200),
    candidates: int = Query(10, ge=1, le=10),
    minimum_score: int = Query(80, ge=80, le=100),
    include_speculative: bool = Query(False),
    analyze_with_ai: bool = Query(False, description="Run research on up to 3 top candidates"),
    ai_limit: int = Query(1, ge=1, le=3),
):
    """Screen one bounded alphabetical slice; optionally research top candidates."""
    scan = await discover(
        universe_offset=universe_offset, universe_limit=universe_limit,
        candidates=candidates, minimum_score=minimum_score,
    )
    ranked, exclusions = _rank_scanner_output(scan, minimum_score, include_speculative)
    research = []
    if analyze_with_ai and ranked:
        # Sequential calls cap simultaneous SEC/LLM pressure and avoid
        # overloading the existing provider rate limits.
        for candidate in ranked[:ai_limit]:
            research.append(await _research_one(candidate))
    return {
        "version": VERSION, "status": "EXPERIMENTAL_SCREENING_AND_UNVERIFIED_RESEARCH",
        "read_only": True, "trading_enabled": False, "autopilot_enabled": False,
        "recommendation_eligible": False, "market": "us_equity",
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
        "ranked_count": len(ranked), "ranked_opportunities": ranked,
        "exclusions": exclusions,
        "ai_research_requested": analyze_with_ai,
        "ai_research_limit": ai_limit if analyze_with_ai else 0,
        "ai_research_count": len(research), "ai_research": research,
        "coverage_note": (
            "Only the requested alphabetical universe page is considered; "
            "up to 10 highest IEX-snapshot-activity symbols are technically scanned. "
            "An empty result does not mean the market has no opportunities. "
            "Scores are unvalidated heuristics, not probabilities or buy/sell signals. "
            "AI analysis is unverified and must not be treated as an investment recommendation."
        ),
        "next_step": "Review AI research evidence and independently verify claims before considering any investment decision.",
    }
