"""EDGE Apex v1.5.4 — paginated adjusted-price retest research (read-only)."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging

import httpx
from fastapi import APIRouter, HTTPException, Query

from market_data import _credentials, DATA_URL, parse_bar
from multi_breakout_stage_backtest import parse_symbols
from retest_validation import validate_symbol, aggregate

router = APIRouter(prefix='/api/backtest', tags=['retest-data-quality'])
log = logging.getLogger('edge-apex.retest-data-quality')
VERSION = '1.5.4'
MAX_PAGES = 8
PAGE_LIMIT = 1000


async def adjusted_history(client: httpx.AsyncClient, symbol: str, start: str, end: str) -> dict:
    """Fetch complete bounded daily IEX history; reject truncation and malformed pages."""
    token = None
    seen_tokens = set()
    by_timestamp = {}
    page_count = 0
    while page_count < MAX_PAGES:
        params = {
            'symbols': symbol, 'timeframe': '1Day', 'start': start, 'end': end,
            'limit': PAGE_LIMIT, 'feed': 'iex', 'adjustment': 'all', 'sort': 'asc',
        }
        if token:
            params['page_token'] = token
        try:
            response = await client.get(DATA_URL, params=params, headers=_credentials())
        except httpx.RequestError as exc:
            raise HTTPException(503, 'Alpaca historical data unavailable') from exc
        if response.status_code == 429:
            raise HTTPException(503, 'Alpaca historical data rate limited')
        if response.status_code >= 400:
            log.warning('Alpaca adjusted bars HTTP %s for %s', response.status_code, symbol)
            raise HTTPException(502, f'Alpaca adjusted bars HTTP {response.status_code}')
        try:
            payload = response.json()
            raw = payload['bars'].get(symbol, [])
            if not isinstance(raw, list):
                raise ValueError('Invalid bar collection')
            for item in raw:
                bar = parse_bar(item)
                stamp = bar['timestamp']
                if stamp in by_timestamp and by_timestamp[stamp] != bar:
                    raise ValueError('Conflicting duplicate candle')
                by_timestamp[stamp] = bar
            next_token = payload.get('next_page_token')
            if next_token is not None and (not isinstance(next_token, str) or not next_token):
                raise ValueError('Invalid pagination token')
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise HTTPException(502, 'Malformed adjusted historical data') from exc
        page_count += 1
        if not next_token:
            return {'bars': [by_timestamp[k] for k in sorted(by_timestamp)],
                    'pages': page_count, 'complete': True, 'adjustment': 'all', 'feed': 'iex'}
        if next_token in seen_tokens:
            raise HTTPException(502, 'Repeated historical pagination token')
        seen_tokens.add(next_token)
        token = next_token
    raise HTTPException(502, 'Historical pagination exceeded safety limit; no partial study returned')


@router.get('/retest-validation/adjusted-market')
async def adjusted_retest_market(
    symbols: str = Query('AAPL,MSFT,NVDA,JPM', min_length=3, max_length=80),
    evaluation_step: int = Query(5, ge=1, le=20),
    holdout_fraction: float = Query(.30, ge=.2, le=.5),
    roundtrip_cost_bps: float = Query(20, ge=0, le=200),
    lookback_days: int = Query(1095, ge=540, le=1825),
):
    try:
        requested = parse_symbols(symbols)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    end = dt.datetime.now(dt.timezone.utc)
    start = end - dt.timedelta(days=lookback_days)
    iso_start, iso_end = start.isoformat(), end.isoformat()
    semaphore = asyncio.Semaphore(2)
    async with httpx.AsyncClient(timeout=35.0) as client:
        benchmark = await adjusted_history(client, 'SPY', iso_start, iso_end)
        if not benchmark['bars']:
            raise HTTPException(502, 'Adjusted SPY benchmark unavailable')

        async def run_one(symbol):
            async with semaphore:
                try:
                    history = await adjusted_history(client, symbol, iso_start, iso_end)
                    study = validate_symbol(symbol, history['bars'], benchmark['bars'],
                                            evaluation_step, holdout_fraction, roundtrip_cost_bps)
                    study['data_quality'] = {
                        'bars': len(history['bars']), 'pages': history['pages'],
                        'pagination_complete': history['complete'], 'adjustment': 'all', 'feed': 'iex',
                    }
                    return study, None
                except HTTPException as exc:
                    return None, {'symbol': symbol, 'reason': 'market_data_unavailable', 'status_code': exc.status_code,
                                  'detail': str(exc.detail)[:120]}
                except (ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError) as exc:
                    return None, {'symbol': symbol, 'reason': 'invalid_or_insufficient_history', 'detail': str(exc)[:120]}

        outcomes = await asyncio.gather(*(run_one(s) for s in requested))
    studies = [s for s, error in outcomes if s is not None]
    failures = [error for s, error in outcomes if error is not None]
    summary = aggregate(studies)
    holdout = summary['holdout']
    jackknife = []
    for excluded in [s['symbol'] for s in studies]:
        subset = [s for s in studies if s['symbol'] != excluded]
        result = aggregate(subset)['holdout']
        jackknife.append({'excluded_symbol': excluded,
                          'remaining_equal_symbol_mean_advantage_pp': result['equal_symbol_mean_retest_minus_baseline_net_pp'],
                          'remaining_contributing_symbols': result['contributing_symbols']})
    return {
        'version': VERSION, 'status': 'complete' if not failures else 'partial' if studies else 'no_successful_symbols',
        'requested_symbols': requested, 'successful_symbols': [s['symbol'] for s in studies], 'failures': failures,
        'benchmark': 'SPY', 'benchmark_data_quality': {'bars': len(benchmark['bars']), 'pages': benchmark['pages'],
                                                      'pagination_complete': True, 'adjustment': 'all', 'feed': 'iex'},
        'lookback_days': lookback_days, 'evaluation_step': evaluation_step,
        'holdout_fraction': holdout_fraction, 'roundtrip_cost_bps': roundtrip_cost_bps,
        'aggregate': summary, 'leave_one_symbol_out_holdout': jackknife,
        'per_symbol': studies,
        'limitations': [
            'Historical split remains exploratory; the retest hypothesis was selected using earlier results.',
            'Adjusted bars reduce corporate-action distortions but IEX volume is partial and may change classifications.',
            'Only 2–4 selected stocks; survivorship and selection biases remain.',
            'Leave-one-symbol-out is a sensitivity check, not independent validation.',
            'Baseline is scheduled dates, not randomized or stage-matched.',
            'Same-close hypothetical execution; assumed cost cancels when comparing equally charged retest and baseline.',
            'Stocks share market regimes and are correlated; no statistical significance established.',
        ],
        'decision': 'RESEARCH_ONLY', 'recommendation_eligible': False,
        'read_only': True, 'trading_enabled': False, 'autopilot_enabled': False,
    }
