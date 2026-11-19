import unittest
from unittest.mock import MagicMock
from paper_order_claims import claim_paper_order, record_paper_order_outcome, create_claim_table


class FakeConnection:
    def __init__(self,rows):
        self.rows=iter(rows);self.statements=[]
    def transaction(self): return self
    def cursor(self): return self
    def __enter__(self): return self
    def __exit__(self,*args): return False
    def execute(self,sql,params=None): self.statements.append((sql,params))
    def fetchone(self): return next(self.rows)


class ClaimTests(unittest.TestCase):
    def test_claim_once(self):
        conn=FakeConnection([{"status":"CLAIMED"}])
        result=claim_paper_order(conn,client_order_id="edge-paper-abc",symbol="spy")
        self.assertTrue(result.claimed)
        self.assertIn("ON CONFLICT",conn.statements[0][0])

    def test_duplicate_not_claimed(self):
        conn=FakeConnection([None,{"status":"UNCERTAIN"}])
        result=claim_paper_order(conn,client_order_id="edge-paper-abc",symbol="SPY")
        self.assertFalse(result.claimed)
        self.assertEqual(result.status,"UNCERTAIN")

    def test_outcome_requires_existing_claim(self):
        conn=FakeConnection([None])
        with self.assertRaises(ValueError):
            record_paper_order_outcome(conn,client_order_id="edge-paper-abc",status="SUBMITTED")

    def test_uncertain_state_supported(self):
        conn=FakeConnection([{"client_order_id":"edge-paper-abc"}])
        record_paper_order_outcome(conn,client_order_id="edge-paper-abc",status="UNCERTAIN")
        self.assertEqual(conn.statements[0][1][0],"UNCERTAIN")

    def test_schema_unique_key(self):
        conn=FakeConnection([])
        create_claim_table(conn)
        self.assertIn("PRIMARY KEY",conn.statements[0][0])


if __name__=="__main__":
    unittest.main()
