"""EDGE Apex v0.9.20: SEC 8-K exhibit discovery with index document types.

Drop-in replacement for filing_catalysts.py. Read-only, no AI claims or trades.
"""
import datetime as dt
import re
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx
from company_research import _headers

UTC = dt.timezone.utc
ITEMS = {"1.01": "MATERIAL_AGREEMENT", "2.02": "RESULTS_OF_OPERATIONS",
         "5.02": "DIRECTORS_OR_OFFICERS", "8.01": "OTHER_EVENTS"}
MAX_BYTES = 900_000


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
    """Read SEC index HTML rows: Seq / Description / Document / Type / Size."""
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


async def _fetch_bytes(client, url, headers, max_bytes=MAX_BYTES):
    # URLs are built internally from validated SEC accession + filename.
    try:
        async with client.stream("GET", url, headers=headers, follow_redirects=False) as response:
            if response.status_code != 200:
                return None, f"HTTP_{response.status_code}"
            data = bytearray()
            async for part in response.aiter_bytes():
                data.extend(part)
                if len(data) > max_bytes:
                    return None, "TOO_LARGE"
            return bytes(data), "RETRIEVED"
    except (httpx.RequestError, ValueError):
        return None, "FETCH_ERROR"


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


def _index_types(html):
    parser = IndexTableParser()
    parser.feed(html)
    found = {}
    for cells in parser.rows:
        # SEC's classic index columns: Seq, Description, Document, Type, Size.
        if len(cells) < 4:
            continue
        for j, cell in enumerate(cells):
            if re.fullmatch(r"EX-99(?:\.\d+)?", cell, flags=re.I):
                # Document is immediately before Type in classic SEC index.
                if j >= 1:
                    name = cells[j - 1].strip()
                    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", name) and ".." not in name:
                        found[name] = cell.upper()
    return found


def _exhibit_candidates(listing, typed):
    candidates = {}
    for name, kind in typed.items():
        if kind in ("EX-99.1", "EX-99.2"):
            candidates[name] = {"name": name, "document_type": kind, "discovery_method": "SEC_INDEX_DOCUMENT_TYPE"}
    for entry in listing:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str):
            continue
        # Filename-only discovery is an explicitly labeled fallback.
        match = re.search(r"(?i)(?:ex(?:hibit)?[-_ ]?99[._-]?([12]))", name)
        if match and name not in candidates:
            candidates[name] = {"name": name, "document_type": f"EX-99.{match.group(1)}",
                                "discovery_method": "FILENAME_HEURISTIC_UNVERIFIED_TYPE"}
    return sorted(candidates.values(), key=lambda x: (x["document_type"], x["name"]))[:2]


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
            base = url.rsplit("/", 1)[0]
            index_url = base + "/index.json"
            listing = []
            index_data, index_status = await _fetch_bytes(client, index_url, headers, max_bytes=400_000)
            if index_data:
                try:
                    import json
                    listing = ((json.loads(index_data).get("directory") or {}).get("item") or [])
                    if not isinstance(listing, list):
                        listing = []
                except (ValueError, TypeError, AttributeError):
                    index_status = "INVALID_INDEX_JSON"
            typed = {}
            # SEC index filename is {accession}-index.htm; index.html also occurs.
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
                    "status": ex_status,
                    "source_excerpt": re.sub(r"\s+", " ", ex_text[:1200]).strip() if ex_text else None,
                    "excerpt_truncated": bool(ex_text and len(ex_text) > 1200),
                    "summary_status": "SOURCE_EXCERPT_ONLY_NOT_INTERPRETED"})
            events.append(event)
    return {"version": "0.9.20", "status": "AVAILABLE" if events else "NO_ELIGIBLE_FILINGS",
            "events": events, "limitations": [
                "SEC document index types identify exhibit classifications, not their factual accuracy or market impact.",
                "Index access can fail; filename heuristics are marked unverified.",
                "Only up to two EX-99.1/EX-99.2 exhibits per filing are inspected.",
                "PDFs and non-HTML attachments are not parsed; excerpts may omit tables or context.",
                "Filing sections and exhibits are source excerpts, not verified investment interpretations.",
            ]}
