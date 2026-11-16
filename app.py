"""EDGE Apex: paper-only order manager. No live trading URL is accepted."""
import os, sqlite3, uuid, datetime as dt, math, asyncio, logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
import httpx
from fastapi import FastAPI, HTTPException, Header, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

PAPER='https://paper-api.alpaca.markets'
DATA='https://data.alpaca.markets'
DB=os.getenv('EDGE_DB_PATH','edge.db')
RISK=0.005; MAX_POS=3; DAILY_BREAKER=0.02; HOLD_DAYS=5
log=logging.getLogger('edge')

def connect():
    c=sqlite3.connect(DB, timeout=15); c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('''CREATE TABLE IF NOT EXISTS trades (id TEXT PRIMARY KEY,symbol TEXT NOT NULL,qty INTEGER NOT NULL,entry_ref REAL NOT NULL,initial_stop REAL NOT NULL,stop REAL NOT NULL,atr REAL NOT NULL,entry_order_id TEXT,stop_order_id TEXT,opened_at TEXT NOT NULL,status TEXT NOT NULL,reason TEXT NOT NULL DEFAULT '',peak REAL NOT NULL, last_price REAL NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT,at TEXT NOT NULL,trade_id TEXT,kind TEXT NOT NULL,detail TEXT NOT NULL)''')
    c.commit();return c

def event(c,tid,kind,detail):
    c.execute('INSERT INTO events(at,trade_id,kind,detail) VALUES (?,?,?,?)',(dt.datetime.now(dt.timezone.utc).isoformat(),tid,kind,str(detail)[:1000]));c.commit()

def token_check(x_edge_token:Optional[str]=Header(None)):
    import secrets
    token=os.getenv('EDGE_APPROVAL_TOKEN','')
    if not token or not x_edge_token or not secrets.compare_digest(token,x_edge_token):raise HTTPException(401,'Approval token required')

def credentials():
    k=os.getenv('APCA_API_KEY_ID');s=os.getenv('APCA_API_SECRET_KEY')
    if not k or not s:raise HTTPException(503,'Alpaca PAPER credentials not configured')
    return {'APCA-API-KEY-ID':k,'APCA-API-SECRET-KEY':s}

async def api(method,path,body=None,market=False):
    # URL never comes from request or environment; paper-only for all orders.
    url=(DATA if market else PAPER)+path
    async with httpx.AsyncClient(timeout=15) as client:
        try:r=await client.request(method,url,headers=credentials(),json=body)
        except httpx.RequestError:raise HTTPException(503,'Broker connection failed')
    if r.status_code>=400:raise HTTPException(502,f'Alpaca paper API error {r.status_code}: {r.text[:240]}')
    return r.json() if r.content else {}

async def market_price(symbol):
    d=await api('GET',f'/v2/stocks/{symbol}/trades/latest?feed=iex',market=True)
    return float(d['trade']['p'])

async def atr(symbol,period=14):
    d=await api('GET',f'/v2/stocks/{symbol}/bars?timeframe=1Day&limit=45&feed=iex&adjustment=split',market=True)
    bars=d.get('bars',[])
    if len(bars)<period+1:raise HTTPException(422,'Insufficient bars to calculate ATR')
    trs=[max(b['h']-b['l'],abs(b['h']-bars[i-1]['c']),abs(b['l']-bars[i-1]['c'])) for i,b in enumerate(bars) if i>0]
    return sum(trs[-period:])/period

class Entry(BaseModel):
    symbol:str=Field(pattern=r'^[A-Za-z]{1,5}$')
    confirm:bool=False

class AppState:
    task=None
    lock=asyncio.Lock()
    paused=False
state=AppState()

@asynccontextmanager
async def lifespan(app):
    c=connect();c.close()
    state.task=asyncio.create_task(loop())
    yield
    state.task.cancel()
    try:await state.task
    except asyncio.CancelledError:pass

app=FastAPI(title='EDGE Apex Paper Only',lifespan=lifespan)

@app.get('/')
def home():return FileResponse(Path(__file__).parent/'static/index.html')

@app.get('/api/status')
async def status():
    c=connect();trades=[dict(r) for r in c.execute('SELECT * FROM trades ORDER BY opened_at DESC LIMIT 30')];events=[dict(r) for r in c.execute('SELECT * FROM events ORDER BY id DESC LIMIT 30')];c.close()
    return {'mode':'PAPER ONLY','paused':state.paused,'settings':{'risk_pct':0.5,'max_positions':3,'max_hold_trading_days':5,'daily_loss_breaker_pct':2,'exit':'ATR trailing'},'configured':bool(os.getenv('APCA_API_KEY_ID') and os.getenv('APCA_API_SECRET_KEY')),'trades':trades,'events':events}

@app.get('/api/account')
async def account(_:None=Depends(token_check)):
    a=await api('GET','/v2/account');p=await api('GET','/v2/positions');return {'account':{'equity':a['equity'],'buying_power':a['buying_power'],'last_equity':a['last_equity'],'status':a['status']},'positions':p}

@app.post('/api/pause')
async def pause(_:None=Depends(token_check)):
    state.paused=True;return {'paused':True,'message':'New entries disabled; existing exits continue'}

@app.post('/api/resume')
async def resume(_:None=Depends(token_check)):
    state.paused=False;return {'paused':False}

@app.post('/api/entry')
async def entry(req:Entry,_:None=Depends(token_check)):
    if not req.confirm:raise HTTPException(422,'Explicit confirmation required')
    if state.paused:raise HTTPException(423,'Entries paused')
    symbol=req.symbol.upper()
    async with state.lock:
        a=await api('GET','/v2/account');positions=await api('GET','/v2/positions')
        equity=float(a['equity']);last=float(a['last_equity'])
        if last>0 and (last-equity)/last>=DAILY_BREAKER:
            state.paused=True;raise HTTPException(423,'Daily equity loss breaker hit; entries paused')
        if a['status']!='ACTIVE':raise HTTPException(423,'Broker account not active')
        if len(positions)>=MAX_POS:raise HTTPException(422,'Maximum open positions reached')
        if any(p['symbol']==symbol for p in positions):raise HTTPException(422,'Symbol already held')
        c=connect()
        if c.execute("SELECT 1 FROM trades WHERE symbol=? AND status NOT IN ('CLOSED','REJECTED')",(symbol,)).fetchone():
            c.close();raise HTTPException(409,'Existing tracked trade or pending order')
        c.close()
        price=await market_price(symbol);vol=await atr(symbol)
        if not (math.isfinite(price) and math.isfinite(vol) and price>0 and vol>0):raise HTTPException(422,'Invalid market data')
        stop=round(price-2*vol,2)
        if stop<=0:raise HTTPException(422,'ATR stop invalid')
        per_share=price-stop
        qty=math.floor(min(equity*RISK/per_share,float(a['buying_power'])/price,equity*0.20/price))
        if qty<1:raise HTTPException(422,'Insufficient risk budget for one share')
        # Bracket: broker-hosted stop and a distant initial take-profit (4R).
        target=round(price+4*per_share,2)
        tid=str(uuid.uuid4());client_id='edge-'+tid[:24]
        c=connect();now=dt.datetime.now(dt.timezone.utc).isoformat()
        c.execute('INSERT INTO trades(id,symbol,qty,entry_ref,initial_stop,stop,atr,opened_at,status,peak,last_price) VALUES (?,?,?,?,?,?,?,?,?,?,?)',(tid,symbol,qty,price,stop,stop,vol,now,'SUBMITTING',price,price));c.commit();event(c,tid,'ENTRY_INTENT',f'{qty} {symbol} ref={price} stop={stop} target={target}');c.close()
        try:
            order=await api('POST','/v2/orders',{'symbol':symbol,'qty':str(qty),'side':'buy','type':'market','time_in_force':'day','order_class':'bracket','take_profit':{'limit_price':str(target)},'stop_loss':{'stop_price':str(stop)},'client_order_id':client_id})
        except HTTPException:
            # Unknown outcome: reconcile by client order ID before any retry.
            c=connect();c.execute('UPDATE trades SET status=? WHERE id=?',('UNKNOWN_SUBMISSION',tid));c.commit();event(c,tid,'SUBMISSION_UNKNOWN','Check Alpaca order by client_order_id before resubmitting');c.close();raise
        c=connect();c.execute('UPDATE trades SET entry_order_id=?,status=? WHERE id=?',(order['id'],'ENTRY_PENDING',tid));c.commit();event(c,tid,'ENTRY_ACCEPTED',order['id']);c.close()
        return {'trade_id':tid,'symbol':symbol,'qty':qty,'entry_reference':price,'initial_stop':stop,'take_profit':target,'paper_order_id':order['id'],'note':'Order accepted, not necessarily filled. Monitor status.'}

async def trading_days_elapsed(iso):
    start=dt.datetime.fromisoformat(iso).date();end=dt.datetime.now(dt.timezone.utc).date()
    return sum((start+dt.timedelta(days=i)).weekday()<5 for i in range(1,(end-start).days+1))

async def reconcile_one(t):
    tid=t['id'];c=connect()
    try:
        orders=await api('GET',f'/v2/orders?status=all&limit=100&nested=true')
        parent=next((o for o in orders if o.get('id')==t['entry_order_id'] or o.get('client_order_id')=='edge-'+tid[:24]),None)
        if parent is None:
            event(c,tid,'RECONCILE_WARNING','Entry order not in recent order list');return
        legs=parent.get('legs') or []
        stop_leg=next((o for o in legs if o.get('type') in ('stop','stop_limit')),None)
        if stop_leg:
            broker_stop=float(stop_leg.get('stop_price') or t['stop'])
            c.execute('UPDATE trades SET stop_order_id=?,stop=? WHERE id=?',(stop_leg['id'],broker_stop,tid));c.commit()
        positions=await api('GET','/v2/positions')
        pos=next((p for p in positions if p['symbol']==t['symbol']),None)
        if not pos:
            if parent['status'] in ('canceled','rejected','expired'):
                c.execute('UPDATE trades SET status=?,reason=? WHERE id=?',('REJECTED',parent['status'],tid));c.commit()
            elif parent['status']=='filled' or t['status'] in ('OPEN','EXIT_PENDING','CLOSE_SUBMITTED'):
                c.execute('UPDATE trades SET status=?,reason=? WHERE id=?',('CLOSED','Position no longer at broker',tid));c.commit();event(c,tid,'CLOSED','Broker position absent')
            return
        if t['status']=='CLOSE_SUBMITTED':
            return  # Await next reconciliation; never resubmit a close blindly
        if t['status']=='EXIT_PENDING':
            if all(leg['status'] in ('filled','canceled','expired','rejected') for leg in legs):
                # After broker confirms all exit legs inactive, request position close once.
                try:
                    await api('DELETE',f"/v2/positions/{t['symbol']}")
                    c.execute('UPDATE trades SET status=?,reason=? WHERE id=?',('CLOSE_SUBMITTED','Time exit submitted; verifying fill',tid));c.commit()
                    event(c,tid,'CLOSE_SUBMITTED','Paper market close requested')
                except HTTPException as exc:event(c,tid,'CLOSE_FAILED',str(exc.detail))
            return
        if not stop_leg or stop_leg['status'] in ('canceled','rejected','expired'):
            state.paused=True;event(c,tid,'CRITICAL','Position present but protective stop missing or inactive; manual intervention required; entries paused');return
        if parent['status'] not in ('filled','partially_filled'):
            event(c,tid,'WARNING','Position present while entry order state unexpected')
        if t['status'] not in ('OPEN','EXIT_PENDING','CLOSE_SUBMITTED'):
            c.execute('UPDATE trades SET status=? WHERE id=?',('OPEN',tid));c.commit();event(c,tid,'OPEN','Broker confirms position and stop leg')
        price=await market_price(t['symbol']);peak=max(t['peak'],price)
        c.execute('UPDATE trades SET peak=?,last_price=? WHERE id=?',(peak,price,tid));c.commit()
        # Only tighten. Do not widen the original protective stop.
        proposed=round(max(t['stop'],peak-2*t['atr']),2)
        # Momentum deterioration proxy: if price < previous peak - 1 ATR, tighten to 1 ATR below price (never above price).
        if price<peak-t['atr']:proposed=max(proposed,round(price-t['atr'],2))
        if proposed>t['stop']+0.02 and proposed<price-0.02 and stop_leg['status'] in ('new','accepted','held'):
            try:
                changed=await api('PATCH',f"/v2/orders/{stop_leg['id']}",{'stop_price':str(proposed)})
                # Replacement can be pending: verify on next reconciliation, not assume protection updated.
                event(c,tid,'STOP_REPLACE_REQUESTED',f'{t["stop"]} -> {proposed}; response={changed.get("status")}')
                # Do not persist proposed stop as confirmed until broker reports replacement.
            except HTTPException as exc:event(c,tid,'STOP_REPLACE_FAILED',str(exc.detail))
        if await trading_days_elapsed(t['opened_at'])>=HOLD_DAYS and t['status']!='EXIT_PENDING':
            # Cancel bracket legs first; do NOT submit a duplicate sell while protective legs are active.
            for leg in legs:
                if leg['status'] not in ('filled','canceled','expired','rejected'):
                    try:await api('DELETE',f"/v2/orders/{leg['id']}")
                    except HTTPException as exc:event(c,tid,'EXIT_CANCEL_FAILED',str(exc.detail));return
            c.execute('UPDATE trades SET status=?,reason=? WHERE id=?',('EXIT_PENDING','Time exit: waiting for cancellation confirmation',tid));c.commit();event(c,tid,'TIME_EXIT_PENDING','Protective legs cancel requested; manual/supervised completion required')
    finally:c.close()

async def tick():
    async with state.lock:
        c=connect();rows=[dict(r) for r in c.execute("SELECT * FROM trades WHERE status IN ('ENTRY_PENDING','UNKNOWN_SUBMISSION','OPEN','EXIT_PENDING','CLOSE_SUBMITTED')")];c.close()
        for t in rows:
            try:await reconcile_one(t)
            except Exception as exc:
                log.exception('Reconciliation failed');c=connect();event(c,t['id'],'RECONCILE_ERROR',str(exc));c.close()

async def loop():
    while True:
        try:await tick()
        except Exception:log.exception('Monitor loop failed')
        await asyncio.sleep(30)

@app.post('/api/reconcile')
async def reconcile(_:None=Depends(token_check)):
    await tick();return {'ok':True}

@app.get('/api/health')
def health():return {'ok':True,'mode':'paper','note':'Not a guarantee of continuous monitoring'}
