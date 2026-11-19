"""Offline tests for bounded, authenticated, read-only Sentinel recovery."""
import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from sentinel_recovery import (
    AGE_LIMITS, RETRY_MINUTES, needs_recovery, reserve_recovery,
    request_stale_recovery, _run_one, recover_research_background,
)
from app import app, token_check


NOW = datetime(2026, 11, 19, 23, 0, tzinfo=timezone.utc)


class FakeConnection:
    def __enter__(self):return self
    def __exit__(self,*args):return False
    def cursor(self):return self
    def execute(self,sql,params=None):
        self.sql=sql
        self.params=params
    def fetchone(self):
        return {"kind":"stock","reserved_at":NOW}


class FakeBackground:
    def __init__(self):
        self.queued=[]
    def add_task(self,callback,*args):
        self.queued.append((callback,args))


class RecoveryTests(unittest.TestCase):
    def test_source_limits_are_conservative(self):
        self.assertEqual(AGE_LIMITS["stock"],timedelta(minutes=45))
        self.assertEqual(AGE_LIMITS["crypto"],timedelta(hours=3))
        self.assertTrue(needs_recovery(None,"stock",now=NOW))
        self.assertFalse(needs_recovery(NOW-timedelta(minutes=44),"stock",now=NOW))
        self.assertTrue(needs_recovery(NOW-timedelta(minutes=46),"stock",now=NOW))
        self.assertFalse(needs_recovery(NOW-timedelta(hours=2),"crypto",now=NOW))
        self.assertTrue(needs_recovery(NOW-timedelta(hours=4),"crypto",now=NOW))
        self.assertTrue(needs_recovery(NOW+timedelta(minutes=7),"stock",now=NOW))
        self.assertTrue(needs_recovery(datetime(2026,11,19,20),"stock",now=NOW))
        with self.assertRaises(ValueError):
            needs_recovery(NOW,"broker",now=NOW)

    def test_lease_atomically_cooldowns_a_single_source(self):
        cur=FakeConnection()
        self.assertTrue(reserve_recovery(cur,"stock"))
        self.assertIn("ON CONFLICT",cur.sql)
        self.assertIn("existing.retry_after <= NOW()",cur.sql)
        self.assertIn("RETURNING reserved_at",cur.sql)
        self.assertIn("existing.state <> 'QUEUED'",cur.sql)
        self.assertIn("INTERVAL '30 minutes'",cur.sql)
        self.assertIn("INTERVAL '15 minutes'",cur.sql)
        self.assertEqual(cur.params,("stock",))
        with self.assertRaises(ValueError):
            reserve_recovery(cur,"orders")

    def test_request_queues_only_stale_sources_and_no_provider_call_inline(self):
        fake=FakeBackground()
        current=datetime.now(timezone.utc)
        latest={"stock":current-timedelta(hours=2),
                "crypto":current-timedelta(minutes=4)}
        with patch("sentinel_recovery.connection",return_value=FakeConnection()), \
             patch("sentinel_recovery.last_saved_timestamps",return_value=latest), \
             patch("sentinel_recovery.reserve_recovery",return_value=NOW) as reserve, \
             patch("sentinel_recovery.run_stock_scan",new_callable=AsyncMock) as stock:
            answer=asyncio.run(request_stale_recovery(fake))
        self.assertEqual(answer["queued"],["stock"])
        self.assertFalse(answer["trading_enabled"])
        self.assertEqual(answer["broker_orders_submitted"],0)
        self.assertEqual(answer["sources"]["crypto"],"fresh")
        self.assertEqual(len(fake.queued),1)
        self.assertEqual(fake.queued[0][1],((("stock",NOW),),))
        reserve.assert_called_once()
        stock.assert_not_awaited()

    def test_no_lease_means_no_extra_provider_scan(self):
        fake=FakeBackground()
        with patch("sentinel_recovery.connection",return_value=FakeConnection()), \
             patch("sentinel_recovery.last_saved_timestamps",
                   return_value={"stock":None,"crypto":None}), \
             patch("sentinel_recovery.reserve_recovery",return_value=None):
            result=asyncio.run(request_stale_recovery(fake))
        self.assertEqual(result["queued"],[])
        self.assertEqual(result["sources"]["stock"],"cooldown_or_in_progress")
        self.assertEqual(result["sources"]["crypto"],"cooldown_or_in_progress")
        self.assertEqual(fake.queued,[])

    def test_background_checks_source_again_and_skips_when_refreshed(self):
        current=datetime.now(timezone.utc)
        latest={"stock":current,"crypto":current}
        with patch("sentinel_recovery.connection",return_value=FakeConnection()), \
             patch("sentinel_recovery.last_saved_timestamps",return_value=latest), \
             patch("sentinel_recovery.record_recovery_result") as record, \
             patch("sentinel_recovery.run_stock_scan",new_callable=AsyncMock) as scan:
            asyncio.run(_run_one("stock",NOW))
        record.assert_called_once_with("stock","SKIPPED_FRESH",NOW)
        scan.assert_not_awaited()

    def test_background_only_accepts_persisted_safe_scan(self):
        with patch("sentinel_recovery.connection",return_value=FakeConnection()), \
             patch("sentinel_recovery.last_saved_timestamps",
                   return_value={"stock":None,"crypto":None}), \
             patch("sentinel_recovery.run_stock_scan",new_callable=AsyncMock,
                   return_value={"run_id":38,"trading_enabled":False}) as stock, \
             patch("sentinel_recovery.record_recovery_result") as record:
            asyncio.run(_run_one("stock",NOW))
        stock.assert_awaited_once()
        record.assert_called_once_with("stock","SUCCEEDED",NOW)

    def test_invalid_persistence_or_reported_execution_fails_closed(self):
        for result in (None,{},{"run_id":1,"trading_enabled":True},
                       {"run_id":1,"trading_enabled":None}):
            with self.subTest(result=result), \
                 patch("sentinel_recovery.connection",return_value=FakeConnection()), \
                 patch("sentinel_recovery.last_saved_timestamps",
                       return_value={"stock":None,"crypto":None}), \
                 patch("sentinel_recovery.run_stock_scan",new_callable=AsyncMock,
                       return_value=result), \
                 patch("sentinel_recovery.record_recovery_result") as record:
                asyncio.run(_run_one("stock",NOW))
                record.assert_called_once_with("stock","FAILED",NOW)

    def test_coinbase_recovery_uses_existing_research_only_scan(self):
        with patch("sentinel_recovery.connection",return_value=FakeConnection()), \
             patch("sentinel_recovery.last_saved_timestamps",
                   return_value={"stock":None,"crypto":None}), \
             patch("sentinel_recovery.crypto_scan",new_callable=AsyncMock,
                   return_value={"run_id":25,"trading_enabled":False}) as crypto, \
             patch("sentinel_recovery.record_recovery_result") as record:
            asyncio.run(recover_research_background((("crypto",NOW),)))
        crypto.assert_awaited_once()
        record.assert_called_once_with("crypto","SUCCEEDED",NOW)

    def test_recovery_is_authenticated_and_broker_order_free(self):
        from sentinel_recovery import router
        self.assertEqual(router.prefix,"/api/sentinel")
        self.assertIn("/api/sentinel/recovery",[r.path for r in router.routes])
        self.assertIn("/api/sentinel/recovery/status",[r.path for r in router.routes])
        app_source=Path("app.py").read_text(encoding="utf-8")
        self.assertIn("app.include_router(sentinel_recovery_router, dependencies=[Depends(token_check)])",
                      app_source)
        text=Path("sentinel_recovery.py").read_text(encoding="utf-8")
        for forbidden in ("alpaca_paper_broker","paper_order_claims",
                          "experimental_paper_tick","submit_order("):
            self.assertNotIn(forbidden,text)
        self.assertNotIn("GET /api/sentinel/recovery",text)
        self.assertEqual(RETRY_MINUTES,15)


if __name__=="__main__":
    unittest.main()
