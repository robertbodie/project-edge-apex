"""EDGE Apex v0.9.24: read-only SEC exhibit-to-XBRL quarterly reconciliation.

No trading, no recommendation, no inference from missing or ambiguous evidence.
"""
import datetime as dt
import re
import httpx
from company_research import SEC, _get, _headers

VERSION = '0.9.24'
CONCEPTS = {
    'revenue': ('RevenueFromContractWithCustomerExcludingAssessedTax', 'RevenueFromContractWithCustomerIncludingAssessedTax', 'Revenues', 'SalesRevenueNet'),
    'net_income': ('NetIncomeLoss',),
}
MONEY = re.compile(r'\$\s*([\d,]+)')
DATE = re.compile(r'quarter\s+ended\s+([A-Z][a-z]+\s+\d{1,2},?\s+20\d{2})', re.I)


def _extract_gaap(exhibit):
    """Only the GAAP Q2 FY27 column in an explicitly labeled CFO table.

    Never use the non-GAAP block or the year-over-year columns.
    """
    raw = exhibit.get('source_excerpt') or ''
    if exhibit.get('status') != 'READABLE' or exhibit.get('document_type') != 'EX-99.2':
        return {}, 'NO_READABLE_EX_99_2'
    anchor = re.search(r'GAAP\s*\(\$\s*in\s*millions,\s*except\s*earnings\s*per\s*share\)', raw, re.I)
    if not anchor:
        return {}, 'GAAP_TABLE_HEADER_NOT_FOUND'
    tail = raw[anchor.end():]
    stop = re.search(r'Non-GAAP\s*\(', tail, re.I)
    if not stop:
        return {}, 'GAAP_TABLE_BOUNDARY_NOT_FOUND'
    gaap = tail[:stop.start()]
    if not re.search(r'Q2\s*FY\s*27\s*Q1\s*FY\s*27\s*Q2\s*FY\s*26', gaap, re.I):
        return {}, 'EXPECTED_QUARTER_COLUMN_LABELS_NOT_FOUND'
    values = {}
    for metric, label in [('revenue', 'Revenue'), ('net_income', 'Net income')]:
        hits = list(re.finditer(r'(?<![A-Za-z])' + re.escape(label) + r'\s*\$\s*([\d,]+)', gaap, re.I))
        if len(hits) != 1:
            continue
        match = hits[0]
        try:
            millions = int(match.group(1).replace(',', ''))
        except ValueError:
            continue
        if 0 < millions < 100_000_000:
            values[metric] = {'value_usd': millions * 1_000_000, 'unit': 'USD',
                              'source_unit': 'USD_millions', 'document_type': 'EX-99.2',
                              'source_url': exhibit.get('source_url'),
                              'extraction_method': 'EXPLICIT_GAAP_FIRST_COLUMN'}
    return values, 'EXTRACTED' if values else 'GAAP_METRICS_NOT_FOUND'


def _period_end(events, accession):
    # Read explicit earnings press release language, not dates from filing metadata.
    for event in events:
        if event.get('accession') != accession:
            continue
        for exhibit in event.get('exhibits') or []:
            if exhibit.get('document_type') != 'EX-99.1' or exhibit.get('status') != 'READABLE':
                continue
            match = DATE.search(exhibit.get('source_excerpt') or '')
            if match:
                try:
                    return dt.datetime.strptime(match.group(1).replace(',', ''), '%B %d %Y').date().isoformat()
                except ValueError:
                    pass
    return None


def _find_xbrl(facts, metric, end, filed_by):
    gaap = ((facts.get('facts') or {}).get('us-gaap') or {})
    candidates = []
    for priority, concept in enumerate(CONCEPTS[metric]):
        for row in (((gaap.get(concept) or {}).get('units') or {}).get('USD') or []):
            try:
                if row.get('end') != end or row.get('form') not in ('10-Q', '10-K'):
                    continue
                start = dt.date.fromisoformat(row['start'])
                end_date = dt.date.fromisoformat(row['end'])
                duration = (end_date - start).days + 1
                if not 70 <= duration <= 110:
                    continue
                filed = dt.date.fromisoformat(row['filed'])
                if filed > filed_by or filed < end_date:
                    continue
                val = row['val']
                if not isinstance(val, (int, float)) or isinstance(val, bool):
                    continue
                candidates.append((priority, filed, concept, row))
            except (KeyError, TypeError, ValueError):
                continue
    if not candidates:
        return None, 'NO_MATCHING_QUARTERLY_XBRL_FACT'
    # Select the highest-priority concept first, then latest filing available by cutoff.
    priority = min(x[0] for x in candidates)
    selected = [x for x in candidates if x[0] == priority]
    newest = max(x[1] for x in selected)
    selected = [x for x in selected if x[1] == newest]
    unique = {x[3]['val'] for x in selected}
    if len(unique) != 1:
        return None, 'CONFLICTING_XBRL_FACTS'
    _, filed, concept, row = selected[0]
    return {'value_usd': row['val'], 'unit': 'USD', 'concept': concept,
            'period_start': row['start'], 'period_end': row['end'],
            'filing_date': filed.isoformat(), 'accession': row.get('accn'),
            'form': row['form'], 'source': 'SEC_COMPANYFACTS'}, 'AVAILABLE'


async def reconcile_quarterly_financials(cik, filing_evidence):
    """One SEC companyfacts request at most. No failure blocks narrative endpoint."""
    out = {'version': VERSION, 'status': 'NOT_EVALUATED', 'method': 'SEC_EXHIBIT_VS_SEC_XBRL',
           'results': [], 'all_metrics_matched': False, 'independent_corroboration_performed': False,
           'recommendation_eligible': False, 'trading_enabled': False, 'autopilot_enabled': False,
           'limitations': ['Both inputs originate from SEC-hosted issuer disclosures; agreement is not independent verification.',
                           'Only explicit GAAP Q2 FY27 CFO commentary first-column figures are parsed.',
                           'No estimates, forecasts, valuation or investment decisions are generated.']}
    events = (filing_evidence or {}).get('events') or []
    if not str(cik).isdigit():
        out['status'] = 'MISSING_CIK'; return out
    target = next((e for e in events if '2.02' in (e.get('sec_reported_items') or [])), None)
    if not target:
        out['status'] = 'NO_RESULTS_FILING'; return out
    exhibit = next((e for e in (target.get('exhibits') or []) if e.get('document_type') == 'EX-99.2'), {})
    extracted, extraction_status = _extract_gaap(exhibit)
    out['extraction_status'] = extraction_status
    out['source_accession'] = target.get('accession')
    period_end = _period_end(events, target.get('accession'))
    out['quarter_end'] = period_end
    if not period_end or not extracted:
        out['status'] = 'INSUFFICIENT_EXHIBIT_EVIDENCE'; return out
    try:
        cutoff = dt.date.fromisoformat(target['filing_date']) + dt.timedelta(days=120)
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            facts = await _get(client, f'{SEC}/api/xbrl/companyfacts/CIK{int(cik):010d}.json', _headers())
    except Exception as exc:
        # Network/provider failures must not take the entire research endpoint down.
        out['status'] = 'XBRL_PROVIDER_UNAVAILABLE'; return out
    for metric in ('revenue', 'net_income'):
        source = extracted.get(metric)
        if not source:
            out['results'].append({'metric': metric, 'status': 'EXHIBIT_METRIC_UNAVAILABLE'}); continue
        xbrl, status = _find_xbrl(facts, metric, period_end, cutoff)
        result = {'metric': metric, 'period_end': period_end, 'exhibit': source, 'xbrl': xbrl}
        if not xbrl:
            result['status'] = status
        elif xbrl['value_usd'] == source['value_usd']:
            result['status'] = 'MATCHED'
            result['difference_usd'] = 0
        else:
            result['status'] = 'MISMATCH'
            result['difference_usd'] = source['value_usd'] - xbrl['value_usd']
        out['results'].append(result)
    out['all_metrics_matched'] = len(out['results']) == 2 and all(r['status'] == 'MATCHED' for r in out['results'])
    out['status'] = 'MATCHED' if out['all_metrics_matched'] else 'PARTIAL_OR_CONFLICTED'
    return out
