"""EDGE Apex v1.5.5 — fixed, exploratory multi-signal research; no trading."""
from __future__ import annotations
import asyncio
import datetime as dt
import math
from statistics import mean
import httpx
from fastapi import APIRouter, HTTPException, Query
from breakout_stage_backtest import _validate
from multi_breakout_stage_backtest import parse_symbols
from retest_data_quality import adjusted_history

router = APIRouter(prefix='/api/backtest', tags=['multi-strategy-research'])
VERSION = '1.5.5'
SIGNALS = ('breakout', 'momentum', 'relative_strength', 'compression')
HORIZON = 5
WARMUP = 100


def research_symbol(symbol, stock_bars, spy_bars, evaluation_step=5, holdout_fraction=.30, cost_bps=20):
    if not 1 <= evaluation_step <= 20 or not .2 <= holdout_fraction <= .5 or not 0 <= cost_bps <= 200:
        raise ValueError('Invalid study settings')
    stock, spy = _validate(stock_bars, 'stock'), _validate(spy_bars, 'SPY')
    dates = sorted(stock.keys() & spy.keys())
    if len(dates) < WARMUP + 2 * HORIZON + 30:
        raise ValueError('Insufficient aligned history')
    split = int(len(dates) * (1 - holdout_fraction))
    if split <= WARMUP + HORIZON:
        raise ValueError('Insufficient development history')
    closes = [float(stock[d]['close']) for d in dates]
    spy_closes = [float(spy[d]['close']) for d in dates]
    highs = [float(stock[d]['high']) for d in dates]
    lows = [float(stock[d]['low']) for d in dates]
    groups = {p: {s: [] for s in (*SIGNALS, 'baseline')} for p in ('development','holdout')}
    counts = {p: 0 for p in groups}
    # Fixed evaluation schedule; disjoint forward windows within each stock.
    last_exit = {'development': -1, 'holdout': -1}
    for i in range(WARMUP - 1, len(dates) - HORIZON - 1, evaluation_step):
        period = 'development' if i < split else 'holdout'
        if period == 'development' and i + HORIZON + 1 >= split:
            continue
        if i <= last_exit[period]:
            continue
        # Indicators use only completed bars through index i.
        breakout = closes[i] > max(highs[i-20:i])
        momentum = closes[i] / closes[i-20] - 1 >= .05
        relative_strength = (closes[i] / closes[i-20] - 1) - (spy_closes[i] / spy_closes[i-20] - 1) >= .03
        recent_range = max(highs[i-10:i]) - min(lows[i-10:i])
        prior_range = max(highs[i-20:i-10]) - min(lows[i-20:i-10])
        compression = prior_range > 0 and recent_range / prior_range <= .8
        flags = dict(zip(SIGNALS, (breakout, momentum, relative_strength, compression)))
        # Signal at close i; enter at next session open, exit after five sessions at close.
        entry = i + 1
        exit_idx = i + HORIZON
        s_entry = float(stock[dates[entry]]['open'])
        b_entry = float(spy[dates[entry]]['open'])
        s_exit = closes[exit_idx]
        b_exit = spy_closes[exit_idx]
        excess_pp = 100 * ((s_exit / s_entry - 1) - (b_exit / b_entry - 1))
        if not math.isfinite(excess_pp):
            continue
        groups[period]['baseline'].append(excess_pp)
        for name, enabled in flags.items():
            if enabled:
                groups[period][name].append(excess_pp)
        counts[period] += 1
        last_exit[period] = exit_idx
    results = {}
    for period, series in groups.items():
        baseline = series['baseline']
        baseline_mean = mean(baseline) if baseline else None
        results[period] = {
            'start_date': dates[0 if period == 'development' else split].isoformat(),
            'end_date': dates[split-1 if period == 'development' else -1].isoformat(),
            'evaluation_count': counts[period],
            'baseline_count': len(baseline),
            'baseline_mean_excess_pp': round(baseline_mean,4) if baseline_mean is not None else None,
            'signals': {}
        }
        for name in SIGNALS:
            events = series[name]
            avg = mean(events) if events else None
            results[period]['signals'][name] = {
                'count': len(events),
                'mean_excess_pp': round(avg,4) if avg is not None else None,
                'mean_net_excess_pp': round(avg - cost_bps/100,4) if avg is not None else None,
                'minus_scheduled_baseline_pp': round(avg-baseline_mean,4) if avg is not None and baseline_mean is not None else None,
            }
    return {'symbol':symbol, 'aligned_sessions':len(dates), 'periods':results}


def aggregate(studies):
    output = {}
    for period in ('development','holdout'):
        output[period] = {}
        for signal in SIGNALS:
            rows = [(s['symbol'],s['periods'][period]['signals'][signal]) for s in studies]
            usable = [(symbol,r) for symbol,r in rows if r['count'] > 0 and r['minus_scheduled_baseline_pp'] is not None]
            vals = [r['minus_scheduled_baseline_pp'] for _,r in usable]
            output[period][signal] = {
                'contributing_symbols':len(usable), 'event_count':sum(r['count'] for _,r in usable),
                'equal_symbol_mean_advantage_pp':round(mean(vals),4) if vals else None,
                'positive_symbol_fraction':round(sum(v>0 for v in vals)/len(vals),4) if vals else None,
                'per_symbol':[{'symbol':symbol,**r} for symbol,r in rows],
            }
    return output


@router.get('/multi-strategy/adjusted-market')
async def multi_strategy_market(
    symbols: str = Query('AAPL,MSFT,NVDA,JPM', min_length=3, max_length=80),
    evaluation_step: int = Query(5, ge=5, le=20),
    holdout_fraction: float = Query(.30, ge=.2, le=.5),
    roundtrip_cost_bps: float = Query(20, ge=0, le=200),
    lookback_days: int = Query(1095, ge=540, le=1825),
):
    try:
        requested = parse_symbols(symbols)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    end = dt.datetime.now(dt.timezone.utc)
    start = end - dt.timedelta(days=lookback_days)
    async with httpx.AsyncClient(timeout=35.0) as client:
        spy = await adjusted_history(client,'SPY',start.isoformat(),end.isoformat())
        if not spy['bars']:
            raise HTTPException(502,'SPY benchmark unavailable')
        semaphore = asyncio.Semaphore(2)
        async def one(symbol):
            async with semaphore:
                try:
                    history = await adjusted_history(client,symbol,start.isoformat(),end.isoformat())
                    result = research_symbol(symbol,history['bars'],spy['bars'],evaluation_step,holdout_fraction,roundtrip_cost_bps)
                    result['data_quality'] = {'bars':len(history['bars']),'pages':history['pages'],'pagination_complete':history['complete']}
                    return result,None
                except HTTPException as exc:
                    return None,{'symbol':symbol,'reason':'market_data_unavailable','status_code':exc.status_code}
                except (ValueError,KeyError,TypeError,ZeroDivisionError,OverflowError) as exc:
                    return None,{'symbol':symbol,'reason':'invalid_history','detail':str(exc)[:160]}
        outcomes = await asyncio.gather(*(one(s) for s in requested))
    studies = [s for s,e in outcomes if s is not None]
    failures = [e for s,e in outcomes if e is not None]
    return {
        'version':VERSION,'status':'complete' if not failures else 'partial' if studies else 'no_successful_symbols',
        'requested_symbols':requested,'successful_symbols':[s['symbol'] for s in studies], 'failures':failures,
        'signals':list(SIGNALS),'horizon_trading_sessions':HORIZON,'evaluation_step':evaluation_step,
        'holdout_fraction':holdout_fraction,'roundtrip_cost_bps':roundtrip_cost_bps,'lookback_days':lookback_days,
        'entry_assumption':'next_session_open','exit_assumption':'fifth_session_close',
        'data_feed':'iex','adjustment':'all','benchmark':'SPY',
        'benchmark_data_quality':{'bars':len(spy['bars']),'pages':spy['pages'],'pagination_complete':spy['complete']},
        'aggregate':aggregate(studies),'per_symbol':studies,
        'signal_definitions':{
            'breakout':'close above previous 20 completed session highs',
            'momentum':'20-session stock close return >= 5%',
            'relative_strength':'20-session stock close return exceeds SPY by >= 3 percentage points',
            'compression':'previous 10-session high-low range <= 80% of preceding 10-session range',
        },
        'limitations':[
            'Hypotheses were chosen after examining prior research; holdout is exploratory, not untouched confirmation.',
            'Only 2–4 selected symbols; survivorship and selection bias; IEX partial-market volume.',
            'Stock signals can overlap and stocks share correlated market regimes.',
            'Scheduled-date baseline contains signal dates; it is not a matched or randomized control.',
            'Same assumed round-trip cost for signal and baseline cancels in their advantage difference.',
            'Next-open prices are hypothetical; actual spreads, fills, borrowing and market impact are unknown.',
            'No significance test, multiple-comparison correction, or established predictive edge.',
        ],
        'decision':'RESEARCH_ONLY','recommendation_eligible':False,
        'read_only':True,'trading_enabled':False,'autopilot_enabled':False,
    }
