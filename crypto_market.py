"""Read-only public Coinbase Exchange spot market quotes."""
import asyncio
import datetime as dt
import logging
import math
import httpx
from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/crypto", tags=["crypto-research"])
PAIRS = ("BTC-USD", "ETH-USD", "SOL-USD")
log = logging.getLogger("edge-apex.crypto")

def number(raw, key):
    try:
        value = float(raw[key])
        return value if math.isfinite(value) and value >= 0 else None
    except (KeyError, ValueError, TypeError):
        return None

@router.get("/market")
async def market():
    async with httpx.AsyncClient(timeout=12.0, headers={"Accept":"application/json", "User-Agent":"EDGE-Apex-Research/0.3"}) as client:
        async def one(pair):
            try:
                response = await client.get("https://api.exchange.coinbase.com/products/" + pair + "/ticker")
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or not number(data, "price"):
                    raise ValueError("Invalid price")
                return {"pair":pair, "price_usd":number(data,"price"), "bid_usd":number(data,"bid"), "ask_usd":number(data,"ask"), "volume_24h_base":number(data,"volume"), "provider_time":data.get("time")}
            except (httpx.HTTPError, ValueError, TypeError):
                log.warning("Coinbase public ticker unavailable: %s",pair)
                return {"pair":pair,"error":"Quote unavailable"}
        results = await asyncio.gather(*(one(pair) for pair in PAIRS))
    if all("error" in item for item in results):
        raise HTTPException(503,"Public crypto market data unavailable")
    return {"provider":"Coinbase Exchange public API","source":"public_not_portfolio","read_only":True,"trading_enabled":False,"autopilot_enabled":False,"retrieved_at":dt.datetime.now(dt.timezone.utc).isoformat(),"markets":results}
