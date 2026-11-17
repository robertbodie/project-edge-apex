"""EDGE Apex v0.9.26 — unified, read-only evidence manifest.

No new network calls. Preserves the original modules as authoritative sources;
missing evidence never becomes a recommendation or a fabricated score.
"""
from datetime import datetime, timezone

VERSION = '0.9.26'

def _obj(value):
    return value if isinstance(value, dict) else {}

def _list(value):
    return value if isinstance(value, list) else []

def _status(value):
    return value if isinstance(value, str) and value else 'UNAVAILABLE'

def _entry(path, value, status, caveat):
    return {'evidence_path': path, 'status': _status(status), 'data_available': value is not None,
            'source_basis': caveat}

def build_unified_evidence(narrative, valuation, intelligence, catalyst_evidence,
                           interpretation, verification, reconciliation, cross_source):
    """Assemble one research manifest from already-fetched results only."""
    narrative, valuation, intelligence = map(_obj, (narrative, valuation, intelligence))
    catalyst_evidence, interpretation, verification = map(_obj, (catalyst_evidence, interpretation, verification))
    reconciliation, cross_source = map(_obj, (reconciliation, cross_source))
    quality = _obj(valuation.get('evidence_quality_gate'))
    market = _obj(valuation.get('market_evidence'))
    technical = _obj(intelligence.get('technical_confirmation'))
    filings = _list(catalyst_evidence.get('events'))
    checks = _list(cross_source.get('events'))
    missing = list(dict.fromkeys(x for x in _list(narrative.get('missing_evidence')) if isinstance(x, str) and x))
    if not filings:
        missing.append('sec_filing_extraction_unavailable')
    if not checks:
        missing.append('corporate_event_source_alignment_unavailable')
    if not cross_source.get('independent_corroboration_performed'):
        missing.append('independent_corporate_event_corroboration_missing')
    if not market.get('timestamp'):
        missing.append('dated_market_reference_missing')
    if not technical.get('confirmation_state'):
        missing.append('technical_confirmation_unavailable')
    missing = list(dict.fromkeys(missing))

    sources = {
        'market': _entry('evidence.market_evidence', market or None,
                         'REFERENCE_PRESENT' if market.get('timestamp') else 'UNAVAILABLE',
                         'Historical provider reference, not necessarily consolidated/live'),
        'technical': _entry('evidence.technical_confirmation', technical or None,
                            technical.get('confirmation_state'), 'Rule-based price-action evidence, not a probability'),
        'financials': _entry('evidence.ttm_financial_evidence', valuation.get('ttm_financial_evidence'),
                             'SEC_DERIVED' if valuation.get('ttm_financial_evidence') else 'UNAVAILABLE',
                             'Issuer XBRL; accounting and restatement basis not independently verified'),
        'cash_flow': _entry('evidence.ttm_cash_flow_evidence', valuation.get('ttm_cash_flow_evidence'),
                             'SEC_DERIVED' if valuation.get('ttm_cash_flow_evidence') else 'UNAVAILABLE',
                             'Capex concept may be broader than property and equipment'),
        'valuation': _entry('evidence.indicative_valuation', valuation.get('indicative_valuation'),
                             'INDICATIVE_ONLY' if valuation.get('indicative_valuation') else 'UNAVAILABLE',
                             'Market price, share count, debt and fair value not independently verified'),
        'filings': _entry('filing_catalyst_evidence', catalyst_evidence or None,
                           catalyst_evidence.get('status'), 'SEC-hosted issuer documents, not external corroboration'),
        'interpretation': _entry('catalyst_interpretation', interpretation or None,
                                  interpretation.get('status'), 'Source excerpts and deterministic patterns only'),
        'provenance': _entry('catalyst_verification', verification or None,
                              verification.get('status'), 'URL and filing metadata checks are not event verification'),
        'quarterly_reconciliation': _entry('quarterly_reconciliation', reconciliation or None,
                                            reconciliation.get('status') or reconciliation.get('overall_status'),
                                            'Issuer exhibit compared with issuer XBRL; not independent'),
        'event_alignment': _entry('cross_source_verification', cross_source or None,
                                   cross_source.get('status'), 'No independent news or counterparty checks'),
    }
    discrepancies = []
    if cross_source.get('financial_reconciliation_is_independent_confirmation') is True:
        discrepancies.append('reconciliation_incorrectly_labeled_independent')
    if cross_source.get('verified_corporate_events', 0) and not cross_source.get('independent_corroboration_performed'):
        discrepancies.append('event_verified_without_independent_check')
    # Do not turn absence of conflicts into an assertion that there are none.
    return {
        'version': VERSION,
        'symbol': narrative.get('symbol') or valuation.get('symbol'),
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'status': 'EVIDENCE_ASSEMBLED_WITH_GAPS' if missing or discrepancies else 'EVIDENCE_ASSEMBLED',
        'evidence_inventory': sources,
        'filings_inspected': len(filings),
        'corporate_event_alignment_records': len(checks),
        'quarterly_reconciliation_status': _status(reconciliation.get('status') or reconciliation.get('overall_status')),
        'independent_event_corroboration_performed': bool(cross_source.get('independent_corroboration_performed')),
        'external_sources_checked': cross_source.get('external_sources_checked', 0),
        'discrepancy_flags': discrepancies,
        'missing_evidence': missing,
        'evidence_quality_status': _status(quality.get('status')),
        'research_signal': 'NEUTRAL',
        'investment_score': None,
        'recommendation_eligible': False,
        'decision': 'WAIT_FOR_RESEARCH',
        'stage_2_readiness': 'PROTOTYPE_INPUT_ONLY',
        'stage_2_note': 'Useful for a cited research prototype; not sufficient for an automated BUY/HOLD/SELL decision.',
        'read_only': True,
        'trading_enabled': False,
        'autopilot_enabled': False,
    }
