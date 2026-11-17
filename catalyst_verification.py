"""EDGE Apex v0.9.23: conservative provenance and comparability checks.

Pure, read-only validation. SEC-hosted content is NOT independent corroboration.
"""
import re
from urllib.parse import urlparse

VERSION = '0.9.23'
ACCESSION = re.compile(r'^\d{10}-\d{2}-\d{6}$')
DOC_TYPE = re.compile(r'^EX-99(?:\.\d+)?$', re.I)


def _url_check(url, accession, cik):
    if not isinstance(url, str) or not url:
        return 'MISSING_URL'
    parsed = urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname != 'www.sec.gov' or parsed.username or parsed.password:
        return 'UNTRUSTED_URL'
    if not ACCESSION.fullmatch(str(accession or '')) or not str(cik or '').isdigit():
        return 'UNVERIFIABLE_ACCESSION_OR_CIK'
    expected = f'/Archives/edgar/data/{int(cik)}/{accession.replace("-", "")}/'
    if not parsed.path.startswith(expected):
        return 'ACCESSION_OR_CIK_PATH_MISMATCH'
    if not parsed.path[len(expected):] or '..' in parsed.path:
        return 'INVALID_DOCUMENT_PATH'
    return 'SEC_URL_METADATA_CONSISTENT'


def verify_catalyst_evidence(filing_evidence, interpretation, valuation):
    """Checks URL/accession structure and prevents mismatched TTM/quarter comparisons."""
    cik = valuation.get('cik')
    filings = (filing_evidence or {}).get('events') or []
    interpreted = (interpretation or {}).get('events') or []
    by_accession = {e.get('accession'): e for e in interpreted if isinstance(e, dict)}
    results = []
    for event in filings[:3]:
        accession = event.get('accession')
        primary = _url_check(event.get('primary_url'), accession, cik)
        exhibit_checks = []
        for exhibit in (event.get('exhibits') or [])[:8]:
            if not isinstance(exhibit, dict):
                continue
            exhibit_checks.append({
                'document_type': exhibit.get('document_type'),
                'source_url': exhibit.get('source_url'),
                'document_status': exhibit.get('status'),
                'url_metadata_check': _url_check(exhibit.get('source_url'), accession, cik),
                'independent_authenticity_verified': False,
            })
        interpreted_event = by_accession.get(accession) or {}
        claims = interpreted_event.get('source_reported_claims') or []
        results.append({
            'accession': accession,
            'filing_date': event.get('filing_date'),
            'primary_url_metadata_check': primary,
            'exhibits': exhibit_checks,
            'source_reported_claims_count': len(claims),
            'corroboration_status': 'NOT_INDEPENDENTLY_CORROBORATED',
            'financial_reconciliation': {
                'status': 'NOT_COMPARABLE',
                'reason': 'Available SEC XBRL values are trailing-twelve-month totals; filing excerpts may report quarterly figures. A metric, unit, period and accounting-basis match is required before comparing.',
                'ttm_revenue_available': isinstance(((valuation.get('ttm_financial_evidence') or {}).get('revenue') or {}).get('value'), (int, float)),
                'ttm_net_income_available': isinstance(((valuation.get('ttm_financial_evidence') or {}).get('net_income') or {}).get('value'), (int, float)),
                'quarterly_figures_reconciled': False,
            },
            'exhaustive_filing_coverage_verified': False,
            'conflict_status': 'NOT_ASSESSED',
        })
    return {
        'version': VERSION,
        'status': 'CHECKS_COMPLETED' if results else 'NO_FILINGS_TO_CHECK',
        'verification_scope': 'SEC_URL_ACCESSION_CIK_CONSISTENCY_ONLY',
        'events': results,
        'independent_corroboration_performed': False,
        'corporate_events_independently_verified': False,
        'financial_claims_reconciled': False,
        'recommendation_eligible': False,
        'read_only': True,
        'trading_enabled': False,
        'autopilot_enabled': False,
        'limitations': [
            'A correctly formed SEC URL is not proof that the document is authentic or its claims are true.',
            'SEC submissions, filing exhibits and SEC XBRL are related issuer/SEC channels, not independent confirmation.',
            'No quarterly financial values are inferred from TTM totals.',
            'No external news, issuer confirmation, filing hash or document signature is independently checked.',
            'No buy/sell/hold decision, investment score or automated trading action is authorized.',
        ],
    }
