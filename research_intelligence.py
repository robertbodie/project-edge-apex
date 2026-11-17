"""EDGE Apex v0.9.15 — technical confirmation and explicit-peer comparison.

Read-only research triage. No orders, forecasts, or investment advice.
"""
import datetime as dt
import math
import re
from fastapi import APIRouter, HTTPException, Query
from valuation_research import valuation_research
from market_data import analyze_symbol, bars

router = APIRouter(prefix='/api/research', tags=['investment-intelligence'])


def _finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _metric(obj, key):
    x = (obj or {}).get(key)
    return x if _finite(x) else None


def technical_confirmation(technical, candles):
    """Require price-action evidence separate from the heuristic setup score."""
    base = {'status': 'UNAVAILABLE', 'setup_score': None, 'setup_strategy': None,
            'confirmation_state': 'INSUFFICIENT_DATA', 'criteria': {},
            'note': 'Confirmation is a descriptive heuristic, not a return forecast.'}
    if not isinstance(technical, dict):
        return base
    opp = technical.get('opportunities') or {}
    indicators = technical.get('indicators') or {}
    base['setup_score'] = _metric(opp, 'best_score')
    base['setup_strategy'] = opp.get('best_strategy')
    if not isinstance(candles, list) or len(candles) < 6:
        return base
    try:
        recent = candles[-6:]
        if any(not all(_finite(c.get(k)) for k in ('open', 'high', 'low', 'close')) for c in recent):
            return base
        last, previous = recent[-1], recent[-2]
        # A daily reversal candidate needs evidence beyond merely being oversold.
        higher_close = last['close'] > previous['close']
        reclaimed_prior_high = last['close'] > previous['high']
        above_short_average = (_metric(indicators, 'sma20') is not None and
                               last['close'] > indicators['sma20'])
        new_five_day_low = last['low'] < min(c['low'] for c in recent[:-1])
        criteria = {'higher_close_than_previous_session': higher_close,
                    'close_above_previous_session_high': reclaimed_prior_high,
                    'close_above_sma20': above_short_average,
                    'new_five_session_low': new_five_day_low}
        base['criteria'] = criteria
        base['status'] = 'EVALUATED'
        if new_five_day_low and not reclaimed_prior_high:
            base['confirmation_state'] = 'DOWNSIDE_CONTINUATION_RISK'
        elif reclaimed_prior_high and higher_close:
            base['confirmation_state'] = 'EARLY_PRICE_CONFIRMATION'
        else:
            base['confirmation_state'] = 'UNCONFIRMED_SETUP'
        base['note'] = ('Daily IEX candles only; confirmation is a rule-based price-action '
                        'observation, not a verified reversal or probability of success.')
        return base
    except (KeyError, TypeError, ValueError):
        return base


def synthesize_research(valuation, technical=None, technical_error=None, candles=None):
    gate = valuation.get('evidence_quality_gate') or {}
    checks = gate.get('calculation_checks') or {}
    metrics = valuation.get('indicative_valuation') or {}
    ttm = valuation.get('ttm_financial_evidence') or {}
    warnings = (valuation.get('data_quality') or {}).get('warnings') or []
    blockers = list(gate.get('blocking_issues') or [])
    unresolved = list(gate.get('unresolved_verification') or [])
    if not gate:
        blockers.append('evidence_quality_gate_missing')
    if valuation.get('valuation_verified') is not False:
        blockers.append('valuation_verification_state_unexpected')
    if gate.get('eligible_for_investment_recommendation') is not False:
        blockers.append('recommendation_gate_not_explicitly_closed')
    rev = _metric(ttm.get('revenue'), 'value')
    income = _metric(ttm.get('net_income'), 'value')
    margin = round(100 * income / rev, 2) if rev and rev > 0 and income is not None else None
    observations = []
    if margin is not None:
        observations.append({'category': 'profitability', 'metric': 'ttm_net_margin_percent',
                             'value': margin, 'interpretation': 'TTM net income / revenue; not a forecast.'})
    for key, label in [('ttm_price_to_earnings', 'ttm_pe'),
                       ('ttm_price_to_sales', 'ttm_price_to_sales'),
                       ('ttm_fcf_yield_percent', 'ttm_fcf_yield_percent')]:
        value = _metric(metrics, key)
        if value is not None:
            observations.append({'category': 'valuation', 'metric': label, 'value': value,
                                 'interpretation': 'Indicative historical-price metric; not fair value.'})
    tech = {'status': 'UNAVAILABLE', 'timeframe': '1Day', 'indicators': None,
            'opportunities': None, 'warning': technical_error}
    if isinstance(technical, dict):
        tech = {'status': 'AVAILABLE', 'timeframe': technical.get('timeframe'),
                'indicators': technical.get('indicators'), 'opportunities': technical.get('opportunities'),
                'warning': 'Technical setup scores are not investment probabilities.'}
    confirmation = technical_confirmation(technical, candles)
    if blockers or not checks.get('ttm_financials_usable'):
        signal = 'CAUTION'
        rationale = 'Critical evidence checks incomplete; inspect source data.'
    else:
        signal = 'NEUTRAL'
        rationale = 'Arithmetic may reconcile, but independent evidence and fair-value verification are outstanding.'
    return {'version': '0.9.15', 'symbol': valuation.get('symbol'),
            'research_signal': signal, 'signal_meaning': 'Research triage, not BUY/SELL/HOLD advice.',
            'rationale': rationale, 'financial_observations': observations,
            'technical_research': tech, 'technical_confirmation': confirmation,
            'evidence_summary': {'status': gate.get('status', 'MISSING'), 'calculation_checks': checks,
                                 'blocking_issues': list(dict.fromkeys(blockers)),
                                 'unresolved_verification': unresolved,
                                 'source_warning_count': len(warnings), 'source_warnings': warnings},
            'research_gaps': list(dict.fromkeys(unresolved +
                (['technical_analysis_unavailable'] if technical is None else []) +
                ['independent_filing_validation', 'consolidated_quote_validation',
                 'peer_valuation_and_forward_assumptions_missing'])),
            'investment_score': None, 'recommendation_eligible': False,
            'decision': 'WAIT_FOR_RESEARCH', 'read_only': True,
            'trading_enabled': False, 'autopilot_enabled': False,
            'retrieved_at_utc': dt.datetime.now(dt.timezone.utc).isoformat()}


@router.get('/intelligence')
async def research_intelligence(symbol: str = Query(..., min_length=1, max_length=15)):
    symbol = symbol.strip().upper()
    if not re.fullmatch(r'[A-Z0-9.-]+', symbol):
        raise HTTPException(422, 'Invalid ticker symbol')
    valuation = await valuation_research(symbol=symbol)
    technical = None
    candles = None
    error = None
    try:
        technical = await analyze_symbol(symbol=symbol, timeframe='1Day')
        # Reuse authenticated market-data endpoint. Confirm only from actual candles.
        history = await bars(symbol=symbol, timeframe='1Day', limit=10, end=None)
        candles = history.get('bars')
        # Do not combine independent requests if their latest sessions disagree.
        indicator_stamp = ((technical.get('indicators') or {}).get('latest_timestamp'))
        if not candles or candles[-1].get('timestamp') != indicator_stamp:
            candles = None
            error = 'technical_bar_snapshot_mismatch'
    except HTTPException as exc:
        error = f'technical_provider_http_{exc.status_code}'
    return synthesize_research(valuation, technical, error, candles)


@router.get('/peer-comparison')
async def peer_comparison(
    symbol: str = Query(..., min_length=1, max_length=15),
    peers: str = Query(..., description='Comma-separated, user-selected tickers; maximum 3'),
):
    """Side-by-side descriptive metrics, not automatic industry peer selection."""
    symbols = [symbol.strip().upper()] + [p.strip().upper() for p in peers.split(',')]
    if not 2 <= len(symbols) <= 4 or len(set(symbols)) != len(symbols):
        raise HTTPException(422, 'Specify 1-3 distinct peer symbols')
    if any(not re.fullmatch(r'[A-Z0-9.-]{1,15}', s) for s in symbols):
        raise HTTPException(422, 'Invalid symbol')
    rows = []
    for ticker in symbols:
        try:
            v = await valuation_research(symbol=ticker)
            metrics = v.get('indicative_valuation') or {}
            gate = v.get('evidence_quality_gate') or {}
            rows.append({'symbol': ticker, 'status': 'AVAILABLE',
                         'metrics': {k: metrics.get(k) for k in (
                             'market_cap_usd', 'enterprise_value_usd',
                             'ttm_price_to_earnings', 'ttm_price_to_sales',
                             'ttm_fcf_yield_percent')},
                         'evidence_status': gate.get('status'),
                         'valuation_verified': False})
        except HTTPException as exc:
            rows.append({'symbol': ticker, 'status': 'UNAVAILABLE',
                         'provider_http_status': exc.status_code, 'metrics': None})
    return {'version': '0.9.15', 'symbol': symbols[0], 'peer_selection': 'USER_SUPPLIED',
            'comparison': rows, 'ranking': None, 'investment_score': None,
            'decision': 'WAIT_FOR_RESEARCH', 'read_only': True,
            'trading_enabled': False, 'autopilot_enabled': False,
            'limitations': ['Peer industry and accounting comparability are not verified.',
                            'Historical IEX prices are not consolidated live quotes.',
                            'Metrics may represent different financial reporting dates.',
                            'Side-by-side ratios do not establish relative fair value.']}
