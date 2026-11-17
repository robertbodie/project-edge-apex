"""EDGE Apex v0.9.25: evidence alignment, NOT external event corroboration.

Read-only. Never promote SEC-hosted issuer claims to independent confirmation.
"""
VERSION = '0.9.25'

def _reconciliation_status(data):
    if not isinstance(data, dict):
        return 'UNAVAILABLE'
    # Preserve the reconciliation module's own semantics rather than guessing.
    for key in ('status', 'overall_status', 'reconciliation_status'):
        val = data.get(key)
        if isinstance(val, str):
            return val
    return 'STATUS_NOT_EXPOSED'

def cross_verify_events(filing_evidence, interpretation, provenance, quarterly):
    filings = (filing_evidence or {}).get('events') or []
    provenance_events = (provenance or {}).get('events') or []
    interpretation_events = (interpretation or {}).get('events') or []
    pmap = {e.get('accession'): e for e in provenance_events if isinstance(e, dict) and e.get('accession')}
    imap = {e.get('accession'): e for e in interpretation_events if isinstance(e, dict) and e.get('accession')}
    results = []
    for f in filings[:3]:
        if not isinstance(f, dict):
            continue
        acc = f.get('accession')
        p = pmap.get(acc) or {}
        i = imap.get(acc) or {}
        primary_ok = p.get('primary_url_metadata_check') == 'SEC_URL_METADATA_CONSISTENT'
        exhibits = p.get('exhibits') or []
        exhibit_checks = [x.get('url_metadata_check') for x in exhibits if isinstance(x, dict)]
        exhibit_urls_ok = bool(exhibit_checks) and all(x == 'SEC_URL_METADATA_CONSISTENT' for x in exhibit_checks)
        claim_count = len(i.get('source_reported_claims') or [])
        results.append({
            'accession': acc,
            'filing_date': f.get('filing_date'),
            'issuer_document_provenance': 'METADATA_CONSISTENT' if primary_ok else 'UNVERIFIED',
            'exhibit_document_provenance': 'METADATA_CONSISTENT' if exhibit_urls_ok else ('NO_EXHIBITS' if not exhibit_checks else 'UNVERIFIED'),
            'source_reported_claims_count': claim_count,
            'independent_event_status': 'NOT_CORROBORATED',
            'external_sources_checked': 0,
            'conflict_status': 'NOT_ASSESSED',
            'research_use': 'SOURCE_EVIDENCE_ONLY',
            'notes': 'SEC filing, exhibits and CompanyFacts share an issuer disclosure basis; they do not independently corroborate a corporate event.',
        })
    return {
        'version': VERSION,
        'status': 'SOURCE_ALIGNMENT_COMPLETED' if results else 'NO_EVENTS',
        'events': results,
        'quarterly_reconciliation_reported_status': _reconciliation_status(quarterly),
        'financial_reconciliation_is_independent_confirmation': False,
        'independent_corroboration_performed': False,
        'external_sources_checked': 0,
        'verified_corporate_events': 0,
        'conflicts_resolved': False,
        'recommendation_eligible': False,
        'decision': 'WAIT_FOR_RESEARCH',
        'read_only': True,
        'trading_enabled': False,
        'autopilot_enabled': False,
        'next_required_evidence': [
            'Independent reporting or primary counterparty confirmation for material corporate events',
            'Reliable external source retrieval with date, URL and exact claim matching',
            'Explicit contradiction detection and manual review for high-impact events',
        ],
    }
