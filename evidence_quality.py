"""EDGE Apex v0.9.13 — conservative valuation evidence-quality gate.

Evaluates an existing valuation API response; never issues investment advice.
"""
import datetime as dt
import math

UTC = dt.timezone.utc


def _date(value):
    try:
        return dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _warn_from(node, path, warnings):
    if isinstance(node, dict):
        warning = node.get('warning')
        if isinstance(warning, str) and warning:
            warnings.append({'source': path, 'code': warning})
        for key, value in node.items():
            if key not in ('warning', 'components'):
                _warn_from(value, f'{path}.{key}', warnings)


def assess_valuation_evidence(result):
    """Return explainable gates; caller must not use this as a buy/sell signal."""
    quality = result.get('data_quality') or {}
    market = result.get('market_evidence') or {}
    share = result.get('share_count_evidence') or {}
    ttm_fin = result.get('ttm_financial_evidence') or {}
    ttm_flow = result.get('ttm_cash_flow_evidence') or {}
    values = result.get('indicative_valuation') or {}
    now = dt.datetime.now(UTC)
    warnings = [{'source': 'data_quality', 'code': code}
                for code in quality.get('warnings', []) if isinstance(code, str)]
    for name in ('ttm_financial_evidence', 'ttm_cash_flow_evidence', 'annual_cash_flow_evidence'):
        _warn_from(result.get(name), name, warnings)
    # Keep source-specific provenance, but avoid identical duplicate records.
    unique = list({(w['source'], w['code']): w for w in warnings}.values())

    price = _number(market.get('reference_price_usd'))
    share_value = _number(share.get('value'))
    share_date = _date(share.get('period_end'))
    age = (now.date() - share_date).days if share_date else None
    price_age = _number(market.get('price_age_hours'))
    price_ok = (price is not None and price > 0 and price_age is not None
                and 0 <= price_age <= 168 and market.get('feed') == 'iex'
                and market.get('is_live_quote') is False)
    shares_ok = (share_value is not None and share_value > 0 and age is not None
                 and 0 <= age <= 180)

    ttm_keys = ('revenue', 'net_income')
    ttm_ends = [(_date((ttm_fin.get(k) or {}).get('period_end'))) for k in ttm_keys]
    flow_end = _date(ttm_flow.get('operating_cash_flow', {}).get('period_end')) if isinstance(ttm_flow.get('operating_cash_flow'), dict) else None
    ttm_periods_match = (all(ttm_ends) and ttm_ends[0] == ttm_ends[1]
                         and flow_end == ttm_ends[0]
                         and bool(ttm_flow.get('periods_match')))
    ttm_numbers_ok = all(_number((ttm_fin.get(k) or {}).get('value')) is not None
                         for k in ttm_keys) and _number(ttm_flow.get('free_cash_flow_usd')) is not None
    ttm_recent = bool(ttm_ends[0] and 0 <= (now.date() - ttm_ends[0]).days <= 180)
    ttm_usable = bool(ttm_periods_match and ttm_numbers_ok and ttm_recent)

    market_cap = _number(values.get('market_cap_usd'))
    market_cap_reconciles = bool(market_cap is not None and price_ok and shares_ok
        and abs(market_cap - price * share_value) <= max(1, abs(market_cap) * 1e-8))

    critical = []
    if not price_ok: critical.append('reference_price_missing_or_stale')
    if not shares_ok: critical.append('reported_share_count_missing_or_stale')
    if not market_cap_reconciles: critical.append('market_cap_missing_or_inconsistent')
    if not ttm_usable: critical.append('ttm_financials_missing_misaligned_or_stale')

    unresolved = [
        'iex_price_not_consolidated_or_live',
        'share_class_and_corporate_actions_not_verified',
        'sec_filing_and_restatement_basis_not_independently_verified',
        'debt_completeness_not_verified',
        'capex_definition_not_standardized_across_issuers',
    ]
    # Explicitly keep unresolved evidence from being mistaken for certification.
    return {
        'version': '0.9.13',
        'status': 'INSUFFICIENT_EVIDENCE' if critical else 'INDICATIVE_ONLY',
        'calculation_checks': {
            'reference_price_usable': price_ok,
            'reported_shares_recent': shares_ok,
            'market_cap_reconciles': market_cap_reconciles,
            'ttm_periods_match': bool(ttm_periods_match),
            'ttm_financials_usable': ttm_usable,
        },
        'blocking_issues': critical,
        'unresolved_verification': unresolved,
        'source_warnings': unique,
        'warning_count': len(unique),
        'valuation_verified': False,
        'eligible_for_investment_recommendation': False,
        'investment_score': None,
        'decision': 'WAIT_FOR_RESEARCH',
        'read_only': True,
        'trading_enabled': False,
        'autopilot_enabled': False,
    }
