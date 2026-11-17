"""EDGE Apex v1.2.1 — SEC filing retrieval cache; read-only.

Drop-in filing_catalysts.py replacement. Caches only successful bounded SEC archive
responses; never caches errors, partial downloads, or oversized documents.
Cache is per-process, expires after 15 minutes, and is not an authenticity check.
"""
import asyncio
import datetime as dt
import json
import re
import time
from collections import OrderedDict
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx
from company_research import _headers

UTC = dt.timezone.utc
ITEMS = {"1.01": "MATERIAL_AGREEMENT", "2.02": "RESULTS_OF_OPERATIONS",
         "5.02": "DIRECTORS_OR_OFFICERS", "8.01": "OTHER_EVENTS"}
MAX_BYTES = 900_000
CACHE_TTL_SECONDS = 900
CACHE_MAX_ENTRIES = 64
_CACHE = OrderedDict()
_INFLIGHT = {}
_CACHE_LOCK = None
_CACHE_LOOP = None


def _cache_state():
    """Bind synchronization primitives to the active event loop (safe in test runners)."""
    global _CACHE_LOCK, _CACHE_LOOP
    loop = asyncio.get_running_loop()
    if _CACHE_LOOP is not loop:
        _CACHE.clear()
        _INFLIGHT.clear()
        _CACHE_LOCK = asyncio.Lock()
        _CACHE_LOOP = loop
    return _CACHE_LOCK


class TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.hidden.append(tag)
        elif not self.hidden and tag in ("p", "div", "br", "tr", "h1", "h2", "h3", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        elif not self.hidden and tag in ("p", "div", "tr", "h1", "h2", "h3", "li"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


class IndexTableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.row, self.cell, self.in_cell, self.in_row = [], [], [], False, False

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.in_row, self.row = True, []
        elif self.in_row and tag in ("td", "th"):
            self.in_cell, self.cell = True, []

    def handle_data(self, data):
        if self.in_cell:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.in_cell:
            self.row.append(" ".join("".join(self.cell).split()))
            self.in_cell = False
        elif tag == "tr" and self.in_row:
            if self.row:
                self.rows.append(self.row)
            self.in_row = False


def _url(cik, accession, name):
    if not str(cik).isdigit() or not isinstance(accession, str) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        return None
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", name) or ".." in name:
        return None
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{name}"


async def _download_bytes(client, url, headers, max_bytes):
    try:
        async with client.stream("GET", url, headers=headers, follow_redirects=False) as response:
            if response.status_code != 200:
                return None, f"HTTP_{response.status_code}"
            # Check declared size, but still enforce limit on actual decoded bytes.
            length = response.headers.get("content-length")
            if length and length.isdigit() and int(length) > max_bytes:
                return None, "TOO_LARGE"
            data = bytearray()
            async for part in response.aiter_bytes():
                data.extend(part)
                if len(data) > max_bytes:
                    return None, "TOO_LARGE"
            return bytes(data), "RETRIEVED"
    except (httpx.RequestError, ValueError):
        return None, "FETCH_ERROR"


async def _fetch_bytes(client, url, headers, max_bytes=MAX_BYTES):
    """Coalesce concurrent downloads and cache successful SEC archive documents.

    Cache key includes max_bytes, preventing a permissive cached response from
    bypassing a smaller caller limit. Only validated SEC archive URLs are cached.
    """
    parsed = urlparse(url)
    allowed = (parsed.scheme == "https" and parsed.hostname == "www.sec.gov"
               and parsed.port is None and not parsed.query and not parsed.fragment
               and re.fullmatch(r"/Archives/edgar/data/\d+/\d+/[A-Za-z0-9_.-]+", parsed.path)
               and ".." not in parsed.path)
    if not allowed:
        return None, "INVALID_SEC_URL"
    key = (url, max_bytes)
    lock = _cache_state()
    async with lock:
        now = time.monotonic()
        item = _CACHE.get(key)
        if item and item[0] > now:
            _CACHE.move_to_end(key)
            return item[1], "RETRIEVED"
        if item:
            _CACHE.pop(key, None)
        task = _INFLIGHT.get(key)
        if task is None:
            task = asyncio.create_task(_download_bytes(client, url, headers, max_bytes))
            _INFLIGHT[key] = task
    try:
        data, status = await asyncio.shield(task)
    finally:
        # Only the owner of the active task may clear it. Cancellation of one
        # waiter must not cancel a shared request or break other waiters.
        if task.done():
            async with lock:
                if _INFLIGHT.get(key) is task:
                    _INFLIGHT.pop(key, None)
                    if not task.cancelled() and task.exception() is None:
                        result_data, result_status = task.result()
                        if result_status == "RETRIEVED" and result_data is not None:
                            _CACHE[key] = (time.monotonic() + CACHE_TTL_SECONDS, result_data)
                            _CACHE.move_to_end(key)
                            while len(_CACHE) > CACHE_MAX_ENTRIES:
                                _CACHE.popitem(last=False)
    return data, status


async def _fetch_text(client, url, headers):
    data, status = await _fetch_bytes(client, url, headers)
    if data is None:
        return None, status
    if urlparse(url).path.lower().endswith(".pdf") or data[:4] == b"%PDF":
        return None, "PDF_NOT_PARSED"
    try:
        parser = TextParser()
        parser.feed(data.decode("utf-8", errors="replace"))
        text = "".join(parser.parts)
        text = re.sub(r"[ \t\r\f\v]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return (text, "READABLE") if len(text) >= 100 else (None, "INSUFFICIENT_TEXT")
    except (ValueError, UnicodeError):
        return None, "PARSE_ERROR"


def _sections(text, reported_items):
    pattern = re.compile(r"(?im)^\s*Item\s+(1\.01|2\.02|5\.02|8\.01|9\.01)\s*[.\-:— ]*[^\n]{0,130}")
    headings = list(pattern.finditer(text))
    selected = {}
    for i, match in enumerate(headings):
        code = match.group(1)
        if code not in ITEMS or code not in reported_items:
            continue
        end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        body = text[match.end():end].strip()
        if len(body) < 35:
            continue
        record = {"item": code, "category": ITEMS[code], "heading": match.group(0).strip()[:160],
                  "source_excerpt": re.sub(r"\s+", " ", body[:900]).strip(),
                  "excerpt_truncated": len(body) > 900,
                  "summary_status": "SOURCE_EXCERPT_ONLY_NOT_INTERPRETED"}
        if code not in selected or len(record["source_excerpt"]) > len(selected[code]["source_excerpt"]):
            selected[code] = record
    return list(selected.values())[:4]


def _valid_document_name(name):
    return (isinstance(name, str) and
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", name) is not None and
            ".." not in name and "." in name and
            name.lower().endswith((".htm", ".html", ".txt", ".pdf")))


def _index_types(html):
    parser = IndexTableParser()
    parser.feed(html)
    found = {}
    for cells in parser.rows:
        for j, cell in enumerate(cells):
            kind = cell.strip().upper()
            if kind not in ("EX-99.1", "EX-99.2") or j < 1:
                continue
            name = cells[j - 1].strip()
            if _valid_document_name(name):
                found[name] = kind
    return found


def _exhibit_candidates(listing, typed):
    candidates = {}
    for name, kind in typed.items():
        if kind in ("EX-99.1", "EX-99.2") and _valid_document_name(name):
            candidates[name] = {"name": name, "document_type": kind,
                                "discovery_method": "SEC_INDEX_DOCUMENT_TYPE"}
    for entry in listing:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not _valid_document_name(name):
            continue
        match = re.search(r"(?i)ex(?:hibit)?[-_ ]?99[._-]?([12])(?:[^0-9]|$)", name)
        if match and name not in candidates:
            candidates[name] = {"name": name, "document_type": f"EX-99.{match.group(1)}",
                                "discovery_method": "FILENAME_HEURISTIC_UNVERIFIED_TYPE"}
    ordered = sorted(candidates.values(), key=lambda x: (
        x["discovery_method"] != "SEC_INDEX_DOCUMENT_TYPE", x["name"]))
    chosen = {}
    for candidate in ordered:
        chosen.setdefault(candidate["document_type"], candidate)
    return [chosen[k] for k in ("EX-99.1", "EX-99.2") if k in chosen]


def _referenced_exhibit_types(text):
    if not text:
        return []
    return [f"EX-99.{n}" for n in ("1", "2") if re.search(
        rf"(?i)\b(?:exhibit|ex\.)\s*99\s*[.\-]\s*{n}\b", text)]


async def extract_filing_catalysts(submissions, cik, max_filings=3):
    recent = ((submissions.get("filings") or {}).get("recent") or {})
    forms = recent.get("form") or []
    accessions = recent.get("accessionNumber") or []
    primary = recent.get("primaryDocument") or []
    dates = recent.get("filingDate") or []
    items_column = recent.get("items") or []
    today = dt.datetime.now(UTC).date()
    events = []
    headers = _headers()
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        for i, form in enumerate(forms):
            if len(events) >= max_filings:
                break
            if form not in ("8-K", "8-K/A") or i >= min(len(accessions), len(primary), len(dates)):
                continue
            try:
                filed = dt.date.fromisoformat(dates[i])
                if not 0 <= (today - filed).days <= 180:
                    continue
            except (ValueError, TypeError):
                continue
            accession = accessions[i]
            url = _url(cik, accession, primary[i])
            if not url or not url.lower().endswith((".htm", ".html", ".txt")):
                continue
            raw = items_column[i] if i < len(items_column) else ""
            reported = sorted(set(re.findall(r"(?<!\d)\d{1,2}\.\d{2}(?!\d)", raw if isinstance(raw, str) else "")))
            event = {"filing_date": dates[i], "form": form, "accession": accession,
                     "primary_url": url, "sec_reported_items": reported,
                     "primary_status": "UNAVAILABLE", "item_sections": [], "exhibits": [],
                     "exhibit_discovery_status": "NOT_ATTEMPTED", "market_impact": "UNKNOWN",
                     "sentiment": "NOT_ASSESSED"}
            filing_text, status = await _fetch_text(client, url, headers)
            event["primary_status"] = status
            if filing_text:
                event["item_sections"] = _sections(filing_text, reported)
            event["referenced_exhibit_types"] = _referenced_exhibit_types(filing_text)
            event["primary_provenance"] = {"source": "SEC_EDGAR_ARCHIVE",
                "url": url, "accession": accession, "retrieval_status": status,
                "content_verified_against_filing": False}
            base = url.rsplit("/", 1)[0]
            index_url = base + "/index.json"
            listing = []
            index_data, index_status = await _fetch_bytes(client, index_url, headers, max_bytes=400_000)
            if index_data:
                try:
                    listing = ((json.loads(index_data).get("directory") or {}).get("item") or [])
                    if not isinstance(listing, list):
                        listing = []
                except (ValueError, TypeError, AttributeError):
                    index_status = "INVALID_INDEX_JSON"
            typed = {}
            index_html_url = base + "/" + accession + "-index.htm"
            index_html, html_status = await _fetch_bytes(client, index_html_url, headers, max_bytes=450_000)
            if index_html:
                try:
                    typed = _index_types(index_html.decode("utf-8", errors="replace"))
                except (ValueError, UnicodeError):
                    html_status = "INDEX_PARSE_ERROR"
            candidates = _exhibit_candidates(listing, typed)
            event["exhibit_discovery_status"] = (
                "SEC_DOCUMENT_TYPES_FOUND" if any(c["discovery_method"] == "SEC_INDEX_DOCUMENT_TYPE" for c in candidates)
                else "FILENAME_FALLBACK" if candidates
                else "NO_MATCHING_EXHIBITS_FOUND" if listing or typed
                else "INDEX_UNAVAILABLE")
            event["exhibit_index_status"] = index_status
            event["document_type_index_status"] = html_status
            for candidate in candidates:
                name = candidate["name"]
                exhibit_url = _url(cik, accession, name)
                if not exhibit_url:
                    continue
                if not name.lower().endswith((".htm", ".html", ".txt", ".pdf")):
                    ex_text, ex_status = None, "UNSUPPORTED_FORMAT"
                else:
                    ex_text, ex_status = await _fetch_text(client, exhibit_url, headers)
                event["exhibits"].append({**candidate, "source_url": exhibit_url,
                    "provenance": {"source": "SEC_EDGAR_ARCHIVE", "accession": accession,
                        "document_type_verified_by_index": candidate["discovery_method"] == "SEC_INDEX_DOCUMENT_TYPE",
                        "content_verified_against_filing": False},
                    "status": ex_status,
                    "source_excerpt": re.sub(r"\s+", " ", ex_text[:1200]).strip() if ex_text else None,
                    "excerpt_truncated": bool(ex_text and len(ex_text) > 1200),
                    "summary_status": "SOURCE_EXCERPT_ONLY_NOT_INTERPRETED"})
            found_types = {x["document_type"] for x in event["exhibits"]}
            readable_types = {x["document_type"] for x in event["exhibits"] if x["status"] == "READABLE"}
            event["exhibit_coverage"] = {
                "referenced": event["referenced_exhibit_types"],
                "discovered": sorted(found_types),
                "readable": sorted(readable_types),
                "referenced_but_not_discovered": sorted(set(event["referenced_exhibit_types"]) - found_types),
                "discovered_but_unreadable": sorted(found_types - readable_types),
                "status": ("INCOMPLETE" if (set(event["referenced_exhibit_types"]) - readable_types)
                           else "NO_EXHIBITS_REFERENCED" if not event["referenced_exhibit_types"]
                           else "REFERENCED_EXHIBITS_READABLE"),
                "exhaustive_filing_coverage_verified": False,
            }
            events.append(event)
    return {"version": "0.9.21", "status": "AVAILABLE" if events else "NO_ELIGIBLE_FILINGS",
            "events": events, "limitations": [
                "SEC document index types identify exhibit classifications, not their factual accuracy or market impact.",
                "Index access can fail; filename heuristics are marked unverified.",
                "Only up to one document per EX-99.1/EX-99.2 type per filing is inspected; other exhibits may exist.",
                "Referenced-but-missing exhibits are reported explicitly; no-exhibit-reference is not proof of completeness.",
                "PDFs and non-HTML attachments are not parsed; excerpts may omit tables or context.",
                "Filing sections and exhibits are source excerpts, not verified investment interpretations.",
            ]}
