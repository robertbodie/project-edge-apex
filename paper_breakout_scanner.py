"""Deterministic research scanner for confirmed daily breakout signals.

Consumes closed daily candles only. It never trades, schedules or certifies a
profitable edge. A separate broker execution runner must enforce risk gates.
"""
import datetime as dt
from math import isfinite

from technical_analysis import _atr


def scan_daily_breakout(bars, *, symbol, now=None, lookback=20, atr_period=14):
    if not isinstance(symbol,str) or not symbol or len(symbol)>16 or not all(c.isalnum() or c in ".-" for c in symbol):
        raise ValueError("Invalid symbol")
    if not isinstance(bars,list) or len(bars)<max(lookback+1,atr_period+2):
        return {"status":"INSUFFICIENT_DATA","symbol":symbol,"confirmed":False}
    now=now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    stamps=[]
    for bar in bars:
        if not isinstance(bar,dict):
            raise ValueError("Invalid candle")
        stamp=dt.datetime.fromisoformat(bar["timestamp"].replace("Z","+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("Candle timestamp must be timezone-aware")
        vals=[bar[k] for k in ("open","high","low","close","volume")]
        if not all(type(v) in (float,int) and isfinite(v) for v in vals):
            raise ValueError("Invalid OHLCV")
        if min(vals[:4])<=0 or bar["volume"]<0 or bar["high"]<max(bar["open"],bar["close"]) or bar["low"]>min(bar["open"],bar["close"]):
            raise ValueError("Invalid candle geometry")
        stamps.append(stamp)
    if stamps!=sorted(stamps) or len(set(stamps))!=len(stamps):
        raise ValueError("Candles must be sorted and unique")
    latest=stamps[-1]
    # A daily timestamp is commonly the session OPEN, not its close.
    # Do not treat today's unfinished candle as confirmed.
    eastern=dt.timezone(dt.timedelta(hours=-5))
    # Conservative rule: only scan bars with a calendar date strictly before
    # today's UTC date. This can delay signals but avoids partial-day trades.
    if latest.date()>=now.astimezone(dt.timezone.utc).date() or now-latest>dt.timedelta(days=5):
        return {"status":"UNCONFIRMED_OR_STALE_BAR","symbol":symbol,"confirmed":False}
    resistance=max(bar["high"] for bar in bars[-lookback-1:-1])
    atr=_atr(bars,atr_period)
    close=bars[-1]["close"]
    if atr is None or atr<=0 or close<=resistance:
        return {"status":"NO_BREAKOUT","symbol":symbol,"confirmed":False}
    risk=2*atr
    entry=round(close,2)
    stop=round(entry-risk,2)
    target=round(entry+2*risk,2)
    if stop<=0 or stop>=entry or target<=entry:
        return {"status":"INVALID_RISK_LEVELS","symbol":symbol,"confirmed":False}
    return {"status":"BREAKOUT_CANDIDATE","symbol":symbol.upper(),
            "confirmed":True,"entry":entry,"stop":stop,"target":target,
            "signal_bar":latest.isoformat(),"resistance":round(resistance,4),
            "atr_14":round(atr,4),"strategy_validated":False,
            "read_only":True,
            "note":"Research signal only. Prior close is not a guaranteed executable entry."}
