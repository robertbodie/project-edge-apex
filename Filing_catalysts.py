"""EDGE Apex v0.9.19: bounded, source-linked SEC 8-K section/exhibit evidence.

No LLM, sentiment, forward predictions, or trading actions.
"""
import datetime as dt
import re
from html.parser import HTMLParser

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


def _url(cik, accession, name):
    if not str(cik).isdigit() or not isinstance(accession, str) or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        return None
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", name) or ".." in name:
        return None
    if not name.lower().endswith((".htm", ".html", ".txt")):
        return None
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{name}"


async def _fetch_text(client, url, headers):
    try:
        async with client.stream("GET", url, headers=headers, follow_redirects=False) as response:
            if response.status_code != 200:
                return None, f"HTTP_{response.status_code}"
            chunks = bytearray()
            async for part in response.aiter_bytes():
                chunks.extend(part)
                if len(chunks) > MAX_BYTES:
                    return None, "TOO_LARGE"
            parser = TextParser()
            parser.feed(chunks.decode("utf-8", errors="replace"))
            text = "".join(parser.parts)
            text = re.sub(r"[ \t\r\f\v]+", " ", text)
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            return (text, "READABLE") if len(text) >= 100 else (None, "INSUFFICIENT_TEXT")
    except (httpx.RequestError, UnicodeError, ValueError):
        return None, "FETCH_OR_PARSE_ERROR"


def _sections(text, reported_items):
    # Locate only explicit section headings; avoid interpreting unrelated mentions.
    pattern = re.compile(r"(?im)^\s*Item\s+(1\.01|2\.02|5\.02|8\.01|9\.01)\s*[.\-:— ]*[^\n]{0,130}")
    headings = list(pattern.finditer(text))
    results = []
    for index, match in enumerate(headings):
        code = match.group(1)
        if code not in ITEMS or code not in reported_items:
            continue
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        body = text[match.end():end].strip()
        if len(body) < 35:
            continue
        excerpt = re.sub(r"\s+", " ", body[:900]).strip()
        results.append({"item": code, "category": ITEMS[code],
                        "heading": match.group(0).strip()[:160],
                        "source_excerpt": excerpt,
                        "excerpt_truncated": len(body) > 900,
                        "summary_status": "SOURCE_EXCERPT_ONLY_NOT_INTERPRETED"})
    # Avoid returning duplicate headings from tables of contents.
    selected = {}
    for result in results:
        if result["item"] not in selected or len(result["source_excerpt"]) > len(selected[result["item"]]["source_excerpt"]):
            selected[result["item"]] = result
    return list(selected.values())[:4]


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
            url = _url(cik, accessions[i], primary[i])
            if not url:
                continue
            raw = items_column[i] if i < len(items_column) else ""
            reported = sorted(set(re.findall(r"(?<!\d)\d{1,2}\.\d{2}(?!\d)", raw if isinstance(raw, str) else "")))
            event = {"filing_date": dates[i], "form": form, "accession": accessions[i],
                     "primary_url": url, "sec_reported_items": reported,
                     "primary_status": "UNAVAILABLE", "item_sections": [],
                     "exhibits": [], "market_impact": "UNKNOWN", "sentiment": "NOT_ASSESSED"}
            text, status = await _fetch_text(client, url, headers)
            event["primary_status"] = status
            if text:
                event["item_sections"] = _sections(text, reported)
            # SEC's filing index.json lists actual exhibit filenames and types.
            index_url = url.rsplit("/", 1)[0] + "/index.json"
            try:
                response = await client.get(index_url, headers=headers)
                if response.status_code == 200:
                    listing = ((response.json().get("directory") or {}).get("item") or [])
                    if isinstance(listing, list):
                        for entry in listing:
                            name = entry.get("name") if isinstance(entry, dict) else None
                            if not isinstance(name, str) or not re.search(r"(?i)(?:ex[-_]?99[._-]?1|exhibit[-_]?99[._-]?1)", name):
                                continue
                            exhibit_url = _url(cik, accessions[i], name)
                            if not exhibit_url:
                                continue
                            ex_text, ex_status = await _fetch_text(client, exhibit_url, headers)
                            event["exhibits"].append({
                                "name": name, "source_url": exhibit_url,
                                "status": ex_status,
                                "source_excerpt": re.sub(r"\s+", " ", ex_text[:900]).strip() if ex_text else None,
                                "summary_status": "SOURCE_EXCERPT_ONLY_NOT_INTERPRETED",
                            })
                            if len(event["exhibits"]) >= 2:
                                break
                else:
                    event["exhibit_index_status"] = f"HTTP_{response.status_code}"
            except (httpx.RequestError, ValueError, TypeError, AttributeError):
                event["exhibit_index_status"] = "UNAVAILABLE"
            events.append(event)
    return {"version": "0.9.19", "status": "AVAILABLE" if events else "NO_ELIGIBLE_FILINGS",
            "events": events, "limitations": [
                "Source excerpts are not verified summaries or comprehensive filing interpretations.",
                "Exhibit discovery is filename-based and can miss differently named exhibits.",
                "Excerpts can omit tables, context, footnotes, and material disclosures.",
                "Filing items and exhibits do not establish market impact or future catalysts.",
            ]}
