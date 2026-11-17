"""EDGE Apex v0.9.22 — conservative, read-only interpretation of SEC excerpts.

Does not verify issuer statements, infer sentiment, or generate trade signals.
"""
import re

VERSION = '0.9.22'
CATEGORIES = {
    '1.01': ('Material agreement', 'Review contractual obligations, consideration, conditions and termination terms.'),
    '2.02': ('Results of operations', 'Compare reported results with independently sourced expectations and prior periods.'),
    '5.02': ('Leadership or board change', 'Review appointments, departures, effective dates and governance disclosures.'),
    '8.01': ('Other corporate event', 'Determine the specific event and whether further disclosures are required.'),
}
DATE_RE = re.compile(r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+20\d{2}\b', re.I)
MONEY_RE = re.compile(r'(?<!\w)\$\s?\d[\d,.]*(?:\s?(?:billion|million|thousand))?\b', re.I)
ACTION_RE = re.compile(r'\b(resigned|appointed|acquired|acquire|entered into|announced|terminated|completed|reported)\b', re.I)


def _evidence(source, url, excerpt, accession, item=None, document_type=None):
    """Expose literal excerpt as a quote, not an independently verified fact."""
    if not isinstance(excerpt, str) or not excerpt.strip():
        return None
    clean = re.sub(r'\s+', ' ', excerpt).strip()[:600]
    return {
        'evidence_status': 'SOURCE_REPORTED',
        'corroboration_status': 'NOT_INDEPENDENTLY_CHECKED',
        'source': source,
        'source_url': url,
        'accession': accession,
        'item': item,
        'document_type': document_type,
        'source_quote': clean,
        'excerpt_may_be_incomplete': True,
        'detected_dates': list(dict.fromkeys(DATE_RE.findall(clean)))[:5],
        'detected_amounts': list(dict.fromkeys(MONEY_RE.findall(clean)))[:5],
        'detected_action_words': list(dict.fromkeys(m.group(0).lower() for m in ACTION_RE.finditer(clean)))[:8],
        'extraction_method': 'DETERMINISTIC_PATTERN_MATCHING_NOT_SEMANTIC_VERIFICATION',
    }


def interpret_catalysts(filing_evidence):
    """Pure transformation; no network calls, model calls, or investment actions."""
    events = []
    for event in (filing_evidence or {}).get('events', [])[:3]:
        accession = event.get('accession')
        primary_url = event.get('primary_url')
        claims = []
        for section in (event.get('item_sections') or [])[:4]:
            item = section.get('item')
            if item not in CATEGORIES:
                continue
            claim = _evidence('SEC_PRIMARY_DOCUMENT_EXCERPT', primary_url,
                              section.get('source_excerpt'), accession, item=item)
            if claim:
                claim['disclosure_category'] = CATEGORIES[item][0]
                claim['research_question'] = CATEGORIES[item][1]
                claims.append(claim)
        for exhibit in (event.get('exhibits') or [])[:4]:
            if exhibit.get('status') != 'READABLE':
                continue
            claim = _evidence('SEC_EXHIBIT_EXCERPT', exhibit.get('source_url'),
                              exhibit.get('source_excerpt'), accession,
                              document_type=exhibit.get('document_type'))
            if claim:
                claim['disclosure_category'] = 'Filing exhibit'
                claim['research_question'] = 'Review the complete exhibit and reconcile quantitative claims with SEC XBRL.'
                claims.append(claim)
        coverage = event.get('exhibit_coverage') or {}
        events.append({
            'accession': accession, 'filing_date': event.get('filing_date'),
            'primary_url': primary_url,
            'interpretation_status': 'SOURCE_EXCERPTS_IDENTIFIED' if claims else 'NO_READABLE_EXCERPTS',
            'source_reported_claims': claims,
            'source_reported_claim_count': len(claims),
            'independently_corroborated_claim_count': 0,
            'exhibit_coverage_status': coverage.get('status', 'UNKNOWN'),
            'exhaustive_coverage_verified': False,
            'market_impact': 'UNKNOWN', 'sentiment': 'NOT_ASSESSED',
            'decision_impact': 'NONE',
        })
    return {
        'version': VERSION,
        'status': 'AVAILABLE' if events else 'NO_ELIGIBLE_FILINGS',
        'method': 'DETERMINISTIC_SOURCE_QUOTE_EXTRACTION',
        'events': events,
        'independent_corroboration_performed': False,
        'investment_recommendation_eligible': False,
        'trading_enabled': False, 'autopilot_enabled': False,
        'limitations': [
            'Quoted SEC-hosted text is source-reported evidence, not independent confirmation of the event.',
            'Regex matches identify strings, not verified people, dates, deal values, or financial metrics.',
            'Excerpts are truncated and may omit qualifications, tables, and context.',
            'No independent news, filing authenticity cross-check, market impact, or sentiment verification is performed.',
            'No investment recommendation, trade execution, or AutoPilot action is authorized.',
        ],
    }
