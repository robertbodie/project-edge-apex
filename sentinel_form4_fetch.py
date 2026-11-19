"""Bounded SEC Form 4 document retrieval with source URL validation."""
import logging
import os
import re
from urllib.parse import urlparse
import httpx
import xml.etree.ElementTree as ET
from sentinel_form4 import parse_form4_xml

log = logging.getLogger("edge-apex.form4-fetch")
SEC_ARCHIVE = re.compile(r"^https://www\.sec\.gov/Archives/edgar/data/(\d+)/(\d{18})/([A-Za-z0-9_.-]{1,150})$")
MAX_FILINGS = 2

def validated_archive(url):
    if not isinstance(url, str):
        raise ValueError("Invalid SEC URL")
    match = SEC_ARCHIVE.fullmatch(url)
    if not match or urlparse(url).username:
        raise ValueError("Non-SEC archive URL")
    return match

async def retrieve_form4(filing, *, client):
    match = validated_archive(filing.get("document_url"))
    cik, accession, filename = match.groups()
    folder = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/"
    # Primary filing can be HTML. Resolve the corresponding SEC XML document
    # from the fixed SEC archive directory, never arbitrary user-supplied URLs.
    if filename.lower().endswith(".xml"):
        xml_name = filename
    else:
        index = await client.get(folder + "index.json")
        index.raise_for_status()
        items = index.json().get("directory", {}).get("item", [])
        choices = [item["name"] for item in items if isinstance(item, dict)
                   and isinstance(item.get("name"), str)
                   and re.fullmatch(r"[A-Za-z0-9_.-]{1,150}\.xml", item["name"], re.I)
                   and not item["name"].lower().startswith(("xsl", "filing"))]
        if not choices:
            raise ValueError("No ownership XML document found")
        xml_name = next((name for name in choices if "ownership" in name.lower()), choices[0])
    response = await client.get(folder + xml_name)
    response.raise_for_status()
    if len(response.content) > 1_000_000:
        raise ValueError("Oversized SEC XML")
    try:
        parsed = parse_form4_xml(response.content, source_url=folder + xml_name)
    except (ValueError, ET.ParseError) as exc:
        raise ValueError("SEC XML was not a valid ownership document") from exc
    return parsed["transactions"]

async def enrich_insider_transactions(payload, *, max_candidates=5, max_filings=MAX_FILINGS, client_factory=httpx.AsyncClient):
    agent = os.getenv("SEC_USER_AGENT", "").strip()
    if not agent or "@" not in agent:
        return payload
    async with client_factory(timeout=12.0, follow_redirects=False,
                              headers={"User-Agent":agent, "Accept":"application/json, application/xml"}) as client:
        for candidate in payload.get("candidates", [])[:max_candidates]:
            intel = candidate.get("insider_intelligence")
            if not isinstance(intel, dict) or intel.get("status") != "filing_metadata_only":
                continue
            transactions = []
            attempted = 0
            failed = 0
            for filing in intel.get("filings", [])[:max_filings]:
                attempted += 1
                try:
                    rows = await retrieve_form4(filing, client=client)
                    for row in rows:
                        row["filed_at"] = filing.get("filed_at")
                    transactions.extend(rows[:30])
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                    failed += 1
                    log.warning("SEC Form 4 XML unavailable for %s (%s)", candidate.get("symbol"), type(exc).__name__)
            intel["verified_transactions"] = transactions[:50]
            intel["documents_checked"] = attempted
            intel["documents_unavailable"] = failed
            intel["status"] = "transactions_parsed" if transactions else "no_verified_transactions"
            intel["interpretation"] = ("Reported non-derivative transaction codes parsed; review original footnotes, "
                "derivative tables and reporting delays before drawing conclusions."
                if transactions else "No verified non-derivative transactions extracted from checked documents.")
    return payload
