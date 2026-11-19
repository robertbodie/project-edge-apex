import unittest
from sentinel_form4 import parse_form4_xml

def sample(code, direction, price="12.50"):
    return f"""<ownershipDocument><nonDerivativeTable><nonDerivativeTransaction>
    <securityTitle><value>Common Stock</value></securityTitle>
    <transactionDate><value>2026-11-10</value></transactionDate>
    <transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
    <transactionAmounts><transactionShares><value>100</value></transactionShares>
    <transactionPricePerShare><value>{price}</value></transactionPricePerShare>
    <transactionAcquiredDisposedCode><value>{direction}</value></transactionAcquiredDisposedCode>
    </transactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""

class Form4ParserTests(unittest.TestCase):
    def test_purchase(self):
        row=parse_form4_xml(sample("P","A"))["transactions"][0]
        self.assertEqual(row["direction"],"open_market_purchase")
        self.assertEqual(row["estimated_value"],"1250.00")
        self.assertEqual(row["transaction_date"],"2026-11-10")
    def test_sale(self):
        self.assertEqual(parse_form4_xml(sample("S","D"))["transactions"][0]["direction"],"open_market_sale")
    def test_grant_not_purchase(self):
        self.assertEqual(parse_form4_xml(sample("A","A"))["transactions"][0]["direction"],"other_or_unclassified")
    def test_conflicting_code_not_purchase(self):
        self.assertEqual(parse_form4_xml(sample("P","D"))["transactions"][0]["direction"],"other_or_unclassified")
    def test_missing_price_no_value(self):
        self.assertIsNone(parse_form4_xml(sample("P","A",""))["transactions"][0]["estimated_value"])
    def test_dtd_rejected(self):
        with self.assertRaises(ValueError):
            parse_form4_xml('<!DOCTYPE x [<!ENTITY a "b">]><ownershipDocument/>')
    def test_non_ownership_rejected(self):
        with self.assertRaises(ValueError):
            parse_form4_xml("<html/>")

if __name__=="__main__":
    unittest.main()
