"""Alpaca IEX last-trade reference for experimental paper limit entries."""
import datetime as dt
import math
import httpx
from alpaca_paper_broker import paper_credentials

URL="https://data.alpaca.markets/v2/stocks/{symbol}/trades/latest"


def fresh_entry(signal, *, now=None, client=None):
    """Return repriced bracket levels or None when the trade is stale/unsafe.

    IEX latest trade is a reference, not a guaranteed executable ask.
    """
    now=now or dt.datetime.now(dt.timezone.utc)
    symbol=signal.get("symbol","")
    if not isinstance(symbol,str) or not symbol.isascii() or not symbol or len(symbol)>16 or not all(c.isalnum() or c in ".-" for c in symbol):
        return None
    try:
        entry=float(signal["entry"]);stop=float(signal["stop"]);target=float(signal["target"])
        if not all(math.isfinite(x) for x in (entry,stop,target)) or not 0<stop<entry<target:
            return None
        url=URL.format(symbol=symbol)
        if client is None:
            with httpx.Client(timeout=10.0,follow_redirects=False) as session:
                response=session.get(url,params={"feed":"iex"},headers=paper_credentials())
        else:
            response=client.get(url,params={"feed":"iex"},headers=paper_credentials())
        response.raise_for_status()
        trade=response.json()["trade"]
        price=float(trade["p"])
        stamp=dt.datetime.fromisoformat(trade["t"].replace("Z","+00:00"))
        if stamp.tzinfo is None or not math.isfinite(price) or price<=0:
            return None
        age=(now-stamp).total_seconds()
        if age<0 or age>120 or abs(price/entry-1)>.015:
            return None
        risk=entry-stop
        limit=round(price*1.002,2)
        new_stop=round(limit-risk,2)
        new_target=round(limit+2*risk,2)
        if not 0<new_stop<limit<new_target:
            return None
        return {**signal,"entry":limit,"stop":new_stop,"target":new_target,
                "reference_trade_price":price,"reference_trade_time":stamp.isoformat()}
    except (httpx.HTTPError,ValueError,KeyError,TypeError,OverflowError):
        return None
