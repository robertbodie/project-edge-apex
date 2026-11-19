"""Read-only asynchronous Alpaca watchlist breakout scanner.

No broker orders or scheduling. Uses the existing authenticated Alpaca IEX
market data client and deterministic candidate scanner.
"""
import datetime as dt
from fastapi import APIRouter, HTTPException

from market_data import WATCHLIST, bars
from paper_breakout_scanner import scan_daily_breakout

router = APIRouter(prefix="/api/paper-autopilot", tags=["paper-autopilot"])


async def scan_watchlist(*, symbols=WATCHLIST, now=None, bar_reader=None):
    reader = bar_reader or bars
    now = now or dt.datetime.now(dt.timezone.utc)
    if not isinstance(symbols,(tuple,list)) or not 1<=len(symbols)<=20:
        raise ValueError("Invalid watchlist")
    results=[]
    for symbol in symbols:
        try:
            result=await reader(symbol=symbol,timeframe="1Day",limit=100,end=None)
            candles=result["bars"]
            if result.get("next_page_token"):
                results.append({"symbol":symbol,"status":"PAGINATED_DATA","confirmed":False})
                continue
            candidate=scan_daily_breakout(candles,symbol=symbol,now=now)
            results.append(candidate)
        except (HTTPException, ValueError, KeyError, TypeError) as exc:
            results.append({"symbol":symbol,"status":"DATA_UNAVAILABLE","confirmed":False})
    return {"mode":"RESEARCH_ONLY","execution_enabled":False,
            "scan_time":now.isoformat(),"candidates":results,
            "confirmed_count":sum(item.get("confirmed") is True for item in results)}


@router.get("/scan")
async def paper_autopilot_scan():
    """Read-only candidate discovery; does not submit paper orders."""
    return await scan_watchlist()
