import unittest
from unittest.mock import AsyncMock, MagicMock
from sentinel_form4_fetch import validated_archive, retrieve_form4

class SECDownloadTests(unittest.IsolatedAsyncioTestCase):
    def test_sec_only(self):
        good="https://www.sec.gov/Archives/edgar/data/123/000000012326000001/ownership.xml"
        self.assertEqual(validated_archive(good).group(1),"123")
        for url in ("https://evil.com/Archives/edgar/data/123/000000012326000001/x.xml",
                    "https://www.sec.gov.evil.com/Archives/edgar/data/123/000000012326000001/x.xml",
                    "https://www.sec.gov/Archives/edgar/data/123/../../private.xml"):
            with self.assertRaises(ValueError):
                validated_archive(url)

    async def test_xml_fetch(self):
        response=MagicMock()
        response.content=b'<ownershipDocument><nonDerivativeTable/></ownershipDocument>'
        response.raise_for_status=MagicMock()
        client=MagicMock()
        client.get=AsyncMock(return_value=response)
        rows=await retrieve_form4({"document_url":"https://www.sec.gov/Archives/edgar/data/123/000000012326000001/ownership.xml"},client=client)
        self.assertEqual(rows,[])
        self.assertEqual(client.get.await_count,1)

if __name__=="__main__":
    unittest.main()
