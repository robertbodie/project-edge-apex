"""Operational readiness assessment for EDGE Apex paper autopilot.

Readiness is informational and cannot enable broker execution.
"""
import os


def readiness_report(*, broker_access=False, cash_flows_verified=False,
                     realized_pnl_verified=False, strategy_approved=False,
                     scheduler_verified=False, end_to_end_paper_test=False):
    checks={
        "paper_broker_access":broker_access is True,
        "verified_cash_flows":cash_flows_verified is True,
        "verified_daily_realized_pnl":realized_pnl_verified is True,
        "independent_strategy_approval":strategy_approved is True,
        "secure_scheduler":scheduler_verified is True,
        "verified_end_to_end_paper_order":end_to_end_paper_test is True,
    }
    return {
        "ready_for_unattended_paper_execution":all(checks.values()),
        "paper_only":True,
        "execution_flag_configured":os.getenv("EDGE_PAPER_AUTOPILOT_ENABLED","").lower()=="true",
        "checks":checks,
        "blocking_items":[key for key,passed in checks.items() if not passed],
        "note":"An environment flag alone cannot satisfy operational readiness.",
    }
