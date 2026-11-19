"""PostgreSQL-backed atomic claims for autonomous Alpaca paper order attempts.

A claimed ID is never automatically reclaimed. On timeout or process crash,
operators must reconcile broker orders before explicitly resolving the claim.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class OrderClaim:
    claimed: bool
    client_order_id: str
    status: str


def create_claim_table(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS paper_order_claims (
        client_order_id TEXT PRIMARY KEY,
        symbol TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'CLAIMED',
        broker_order_id TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CHECK (status IN ('CLAIMED','SUBMITTED','UNCERTAIN','REJECTED'))
    )""")


def claim_paper_order(connection, *, client_order_id, symbol):
    """Acquire one durable claim before any broker POST, across workers/restarts."""
    if not isinstance(client_order_id,str) or not client_order_id.startswith("edge-paper-") or len(client_order_id)>48:
        raise ValueError("Invalid paper client order ID")
    if not isinstance(symbol,str) or not symbol or len(symbol)>16 or not all(c.isalnum() or c in ".-" for c in symbol):
        raise ValueError("Invalid symbol")
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("""INSERT INTO paper_order_claims(client_order_id,symbol)
                VALUES (%s,%s) ON CONFLICT (client_order_id) DO NOTHING
                RETURNING status""",(client_order_id,symbol.upper()))
            row=cursor.fetchone()
            if row is not None:
                return OrderClaim(True,client_order_id,"CLAIMED")
            cursor.execute("SELECT status FROM paper_order_claims WHERE client_order_id=%s",(client_order_id,))
            prior=cursor.fetchone()
            return OrderClaim(False,client_order_id,prior["status"] if prior else "UNKNOWN")


def record_paper_order_outcome(connection, *, client_order_id, status, broker_order_id=None):
    """Record broker outcome without making an uncertain order retryable."""
    if status not in ("SUBMITTED","UNCERTAIN","REJECTED"):
        raise ValueError("Invalid claim outcome")
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("""UPDATE paper_order_claims SET status=%s,broker_order_id=%s,
                updated_at=NOW() WHERE client_order_id=%s AND status='CLAIMED'
                RETURNING client_order_id""",(status,broker_order_id,client_order_id))
            if cursor.fetchone() is None:
                raise ValueError("Claim not found or already resolved")
