"""Evidence-only public SEC ownership filing intelligence.

Form 4 is a disclosure category, NOT proof of an insider purchase.
Transaction direction requires parsing and verifying the ownership XML.
"""
from datetime import date

OWNERSHIP_FORMS = {"4", "4/A"}
def summarize_insider_filings(sec_research, *, as_of=None):
    as_of = as_of or date.today()
    if not isinstance(sec_research, dict) or sec_research.get("status") == "unavailable":
        return {"status":"unavailable","verified_transactions":[],
                "interpretation":"No verified insider transactions available",
                "source":"SEC EDGAR","trading_enabled":False}
    filings = []
    for row in sec_research.get("filings", []):
        if not isinstance(row, dict) or row.get("form") not in OWNERSHIP_FORMS:
            continue
        try:
            filed = date.fromisoformat(row["filed_at"])
            if filed > as_of:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        filings.append({"form":row["form"],"filed_at":filed.isoformat(),
                        "document_url":row.get("document_url"),
                        "age_days":(as_of-filed).days,
                        "transaction_direction":"unknown",
                        "transaction_value":"unknown",
                        "transaction_date":"unknown"})
    return {"status":"filing_metadata_only","source":"SEC EDGAR",
            "filing_count":len(filings),"filings":filings,
            "verified_transactions":[],
            "interpretation":"Ownership filings found; purchases, sales, grants and exercises cannot be distinguished without reading the ownership XML.",
            "trading_enabled":False}
