"""Parse SEC Form 4 ownership XML without treating every acquisition as a buy.

Only non-derivative open-market P/A and S/D transactions receive a direction.
This module does not fetch URLs or execute trades.
"""
from datetime import date
from decimal import Decimal, InvalidOperation
import xml.etree.ElementTree as ET

MAX_XML_BYTES = 1_000_000
MAX_TRANSACTIONS = 100

def _value(node, path):
    value = node.findtext(path)
    return value.strip() if isinstance(value, str) else None

def _number(value):
    if value is None:
        return None
    try:
        number = Decimal(value)
        if not number.is_finite() or number < 0 or number > Decimal("1e15"):
            return None
        return number
    except (InvalidOperation, ValueError):
        return None

def parse_form4_xml(content, *, source_url=None):
    if not isinstance(content, (bytes, str)):
        raise ValueError("Invalid XML")
    data = content.encode("utf-8") if isinstance(content, str) else content
    if len(data) > MAX_XML_BYTES or b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("Unsafe or oversized XML")
    root = ET.fromstring(data)
    if root.tag != "ownershipDocument":
        raise ValueError("Not an SEC ownership document")
    rows = []
    for tx in root.findall("./nonDerivativeTable/nonDerivativeTransaction")[:MAX_TRANSACTIONS]:
        code = _value(tx, "./transactionCoding/transactionCode")
        direction_code = _value(tx, "./transactionAmounts/transactionAcquiredDisposedCode/value")
        if code == "P" and direction_code == "A":
            direction = "open_market_purchase"
        elif code == "S" and direction_code == "D":
            direction = "open_market_sale"
        else:
            direction = "other_or_unclassified"
        day = _value(tx, "./transactionDate/value")
        try:
            day = date.fromisoformat(day).isoformat()
        except (TypeError, ValueError):
            day = None
        shares = _number(_value(tx, "./transactionAmounts/transactionShares/value"))
        price = _number(_value(tx, "./transactionAmounts/transactionPricePerShare/value"))
        total = shares * price if shares is not None and price is not None else None
        rows.append({
            "transaction_date": day, "transaction_code": code,
            "acquired_disposed_code": direction_code,
            "direction": direction, "shares": str(shares) if shares is not None else None,
            "price_per_share": str(price) if price is not None else None,
            "estimated_value": str(total) if total is not None else None,
            "value_is_estimated": total is not None,
            "security_title": (_value(tx, "./securityTitle/value") or "")[:100],
            "source_url": source_url, "derivative": False,
        })
    return {"status": "parsed_form4", "transactions": rows,
            "transaction_count": len(rows), "derivative_transactions_excluded": True,
            "source": "SEC EDGAR ownership XML", "trading_enabled": False,
            "note": "P/A and S/D classify reported non-derivative transactions; footnotes and context require human review."}
