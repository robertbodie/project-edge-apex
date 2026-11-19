import unittest
from unittest.mock import AsyncMock, MagicMock
from sentinel_form4_fetch import enrich_insider_transactions, retrieve_form4

class SECResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_xml_is_recoverable(self):
        response=MagicMock()
        response.content=b"<ownershipDocument><broken>"
        response.raise_for_status=MagicMock()
        client=MagicMock()
        client.get=AsyncMock(return_value=response)
        with self.assertRaises(ValueError):
            await retrieve_form4({"document_url":"https://www.sec.gov/Archives/edgar/data/123/000000012326000001/ownership.xml"},client=client)

    async def test_missing_agent_keeps_payload(self):
        import os
        from unittest.mock import patch
        payload={"candidates":[{"symbol":"TEST","insider_intelligence":{"status":"filing_metadata_only","filings":[]}}]}
        with patch.dict(os.environ,{"SEC_USER_AGENT":""}):
            result=await enrich_insider_transactions(payload)
        self.assertIs(result,payload)

if __name__=="__main__":
    unittest.main()
