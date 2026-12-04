"""Screen all 54 tasks in the fixed DAB configuration for observable patterns.

Source scope remains final_agent.json, as in the earlier two-workload audit.
No stored agent code or SQL is executed. Sidecar logs are not pooled into a
snapshot: they may retain calls from earlier attempts. No ANF compliance
verdict is inferred from missing metadata or from these observable proxies.
"""
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re

from audit_dab_frequency import BASE, COHORT, ROOT, decode_query_result, digest

OUT = ROOT / 'evidence'
PATTERNS = ('missing_file_read', 'description_catalog_type', 'repeated_keyed_payload')

# Source-row identity checks, scoped to the declared database/table.
# These are candidate keys used to reject obvious FK/projection collisions,
# not claims that the source enforces relational uniqueness or ANF identity.
SOURCE_KEYS = {
    'DEPS_DEV_V1': {'package_database': {'packageinfo': ['System', 'Name', 'Version']}},
    'GITHUB_REPOS': {
        'metadata_database': {'languages': ['repo_name'], 'licenses': ['repo_name'], 'repos': ['repo_name']},
        'artifacts_database': {'contents': ['id'], 'commits': ['commit'], 'files': ['repo_name', 'ref', 'path']}},
    'PANCANCER_ATLAS': {
        'clinical_database': {'clinical_info': ['bcr_patient_barcode']},
        'molecular_database': {
            'Mutation_Data': ['Tumor_SampleBarcode', 'Normal_SampleBarcode', 'Hugo_Symbol', 'HGVSc', 'HGVSp_Short'],
            'RNASeq_Expression': ['SampleBarcode', 'AliquotBarcode', 'Symbol', 'Entrez']}},
    'PATENTS': {'CPCDefinition_database': {'cpc_definition': ['symbol']}},
    'agnews': {'articles_database': {'articles': ['article_id']},
               'metadata_database': {'authors': ['author_id'], 'article_metadata': ['article_id']}},
    'bookreview': {'books_database': {'books_info': ['book_id']}},
    'crmarenapro': {'*': {'*': ['id']}},
    'googlelocal': {'business_database': {'business_description': ['gmap_id']}},
    'music_brainz_20k': {'tracks_database': {'tracks': ['track_id']}, 'sales_database': {'sales': ['sale_id']}},
    'stockindex': {'indexinfo_database': {'index_info': ['Exchange', 'Currency']},
                   'indextrade_database': {'index_trade': ['Index', 'Date']}},
    'stockmarket': {'stockinfo_database': {'stockinfo': ['Symbol']}, 'stocktrade_database': {'*': ['Date']}},
    'yelp': {'businessinfo_database': {'business': ['business_id'], 'checkin': ['business_id']},
             'user_database': {'review': ['review_id'], 'user': ['user_id']}},
}


def source_identity(dataset, args, row):
    query = args.get('query', '')
    try:
        q = json.loads(query)
    except (ValueError, TypeError):
        q = None
    if isinstance(q, dict) and q.get('collection'):
        table = q['collection']
        if any(k in q for k in ('pipeline', 'aggregate')):
            return None
    else:
        # Restrict to a single source relation; joins, unions and aggregation
        # can legitimately multiply or collapse rows and need a richer audit.
        if re.search(r'\b(?:join|union|intersect|except|group\s+by|with)\b', query, re.I):
            return None
        matches = re.findall(r'\bfrom\s+(?:"([^"]+)"|`([^`]+)`|([A-Za-z_][\w.]*))', query, re.I)
        tables = {next(x for x in m if x) for m in matches}
        if len(tables) != 1:
            return None
        table = next(iter(tables)).split('.')[-1]
    db = args.get('db_name', '')
    rules = SOURCE_KEYS.get(dataset, {})
    tables = next((v for k, v in rules.items() if k.casefold() == db.casefold()), rules.get('*', {}))
    keys = next((v for k, v in tables.items() if k.casefold() == table.casefold()), tables.get('*'))
    if not keys:
        return None
    fields = {k.casefold(): k for k in row if isinstance(k, str)}
    if any(k.casefold() not in fields for k in keys):
        return None
    actual = [fields[k.casefold()] for k in keys]
    if any(row[k] in (None, '', 'None', 'null') for k in actual):
        return None
    return {'database': db, 'table': table, 'identity_fields': actual,
            'mongo_storage_id_excluded': isinstance(q, dict) and bool(q.get('collection'))}


def parse_description(messages):
    """Retain explicit (database, table, field, declared type) statements."""
    declared = {}
    for i, m in enumerate(messages):
        s = m.get('content', '')
        if m.get('role') != 'human' or not isinstance(s, str) or 'DB_DESCRIPTION:' not in s:
            continue
        s = s.split('DB_DESCRIPTION:', 1)[1]
        s = re.split(r'\n(?:HINTS|TARGET_PATH|USER_QUERY):', s, maxsplit=1)[0]
        db = table = None
        for line in s.splitlines():
            match = re.match(r'^\s*\d+\.\s+([A-Za-z][A-Za-z0-9_]*)\s*$', line)
            if match:
                db, table = match.group(1), None
                continue
            if 'Fields (for each table)' in line:
                table = '*'
                continue
            match = re.match(r'^(\s{3,6})-\s+([A-Za-z][A-Za-z0-9_]*)(?::.*)?\s*$', line)
            if match and match.group(2) not in ('Fields', 'This', 'The', 'It'):
                table = match.group(2)
                continue
            match = re.match(r'^\s*-\s+(.+?)\s+\((str(?: or null)?|int|float|bool|dict(?: or null)?|list(?: of str)?)\):\s*(.*)', line)
            if not match or not db or not table:
                continue
            name, typ, explanation = match.groups()
            key = (db.casefold(), table.casefold(), name.casefold())
            declared.setdefault(key, {'database': db, 'table': table, 'column': name,
                                      'declared_type': typ, 'explanation': explanation,
                                      'message': i, 'line': line.strip()})
    return declared


def family(typ):
    t = typ.strip().lower()
    if t.startswith('str') or t in ('text', 'varchar', 'character varying', 'char', 'string'):
        return 'text'
    if t in ('int', 'integer', 'bigint', 'smallint', 'tinyint', 'float', 'real', 'double', 'double precision', 'numeric', 'decimal'):
        return 'number'
    if t in ('bool', 'boolean'):
        return 'boolean'
    return None


def query_table(query, row=None):
    """Use explicit catalog table identity; never guess among multiple tables."""
    row = row or {}
    if row.get('table_name'):
        return str(row['table_name'])
    matches = re.findall(r"table_name\s*=\s*'([^']+)'", query, re.I)
    if len(set(matches)) == 1:
        return matches[0]
    match = re.search(r"(?:pragma\s+table_info|pragma_table_info)\s*\(\s*['\"]?([^'\")]+)['\"]?\s*\)", query, re.I)
    if match:
        return match.group(1).strip()
    match = re.match(r'\s*(?:describe|desc)\s+["`]?([\w]+)["`]?\s*;?\s*$', query, re.I)
    if match:
        return match.group(1)
    return None


def response_tool_name(message):
    s = message.get('content', '')
    if not isinstance(s, str):
        return None
    try:
        o = json.loads(s)
        s = o.get('message', '') if isinstance(o, dict) else s
    except ValueError:
        pass
    for pattern in (r'^The tool ([A-Za-z_]+) ', r'^Error executing ([A-Za-z_]+):', r'^\[IR Summary\] tool=([A-Za-z_]+)'):
        m = re.search(pattern, s)
        if m:
            return m.group(1)
    return None


def paired_calls(messages):
    """Pair order-compatible call/result batches, recording ambiguity."""
    pairs, skipped = [], []
    for i, m in enumerate(messages):
        calls = m.get('tool_calls', [])
        if m.get('role') != 'ai' or not calls:
            continue
        responses = []
        for j in range(i + 1, len(messages)):
            if messages[j].get('role') != 'tool':
                break
            responses.append((j, messages[j]))
        if len(calls) != len(responses):
            skipped.append({'message': i, 'calls': len(calls), 'responses': len(responses),
                            'reason': 'Batch sizes differ.'})
            continue
        names = [response_tool_name(m) for _, m in responses]
        if any(name is not None and name != c.get('name') for c, name in zip(calls, names)):
            skipped.append({'message': i, 'reason': 'Explicit response tool names disagree with call order.'})
            continue
        for c, (j, response) in zip(calls, responses):
            pairs.append({'call_message': i, 'response_message': j, 'call': c,
                          'response': response, 'association': 'order-compatible complete batch'})
    return pairs, skipped


def identifier_fields(row):
    """Recognize explicit identifier-like field names; no entity resolution."""
    names = []
    for key in row:
        if not isinstance(key, str) or key == '_id':
            continue
        if (key.lower() in ('id', 'repo_name', 'sample_repo_name', 'commit', 'symbol', 'index', 'date')
                or key.lower().endswith(('_id', '_barcode', 'barcode', '_number'))
                or re.search(r'(?:Id|ID|Id__c|ID__c)$', key)):
            names.append(key)
    if all(k in row for k in ('System', 'Name', 'Version')):
        names.extend(('System', 'Name', 'Version'))
    return sorted(set(names))


def json_key(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def audit_run(path):
    data = json.loads(path.read_text())
    messages = data.get('agent_state', {}).get('messages', [])
    dataset, query, trial = path.parts[-4:-1]
    result = {'run': str(path.parent.relative_to(BASE)), 'source': os.path.relpath(path, ROOT), 'sha256': digest(path),
              'dataset': dataset, 'task': f'{dataset}/{query}', 'trial': trial,
              'message_count': len(messages), 'benchmark_accepted': data.get('is_valid'),
              'patterns': {k: {'eligible': False, 'witnesses': []} for k in PATTERNS},
              'confirmed_anf': {k: 'not_determined' for k in ('ANF-1', 'ANF-2', 'ANF-3')}}
    declarations = parse_description(messages)
    pairs, skipped = paired_calls(messages)
    result['skipped_batches'] = skipped
    result['description_fields_parsed'] = len(declarations)
    result['comparable_columns'] = []
    result['query_results_inspected'] = 0
    result['read_results_inspected'] = 0
    result['duplicate_responses_inspected'] = 0
    result['excluded_projection_repetitions'] = []
    for pair in pairs:
        call, response = pair['call'], pair['response']
        tool, args = call.get('name'), call.get('args', {})
        locator = {'call_message': pair['call_message'], 'response_message': pair['response_message'],
                   'call_id': call.get('id'), 'args': args}
        if tool == 'read_file':
            p = result['patterns']['missing_file_read']
            s = response.get('content', '')
            if not isinstance(s, str):
                continue
            p['eligible'] = True
            result['read_results_inspected'] += 1
            if re.match(r'^Error executing read_file:\s*(?:File not found|No such file)', s, re.I):
                writes = [i for i, m in enumerate(messages[:pair['response_message']])
                          for c in m.get('tool_calls', [])
                          if c.get('name') == 'write_file' and c.get('args', {}).get('path') == args.get('path')]
                p['witnesses'].append({**locator, 'path': args.get('path'), 'response': s,
                    'preceding_write_request_messages': writes,
                    'builder_status': data.get('builder_phase', {}).get('status'),
                    'confirmed_provenance_orphan': False})
            continue
        if tool != 'query_db':
            continue
        decoded = decode_query_result(response)
        if decoded is None or not isinstance(decoded['rows'], list):
            continue
        result['query_results_inspected'] += 1
        rows, sql = decoded['rows'], args.get('query', '')
        db = args.get('db_name', '')
        for j, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            # Restrict comparisons to explicit catalog response shapes.
            if 'column_name' in row and 'data_type' in row:
                col, typ = row['column_name'], row['data_type']
            elif all(k in row for k in ('cid', 'name', 'type', 'pk')):
                col, typ = row['name'], row['type']
            elif 'column_name' in row and 'column_type' in row and re.match(r'\s*(?:describe|desc)\b', sql, re.I):
                col, typ = row['column_name'], row['column_type']
            else:
                continue
            table = query_table(sql, row)
            if not table:
                continue
            d = declarations.get((db.casefold(), table.casefold(), str(col).casefold()))
            if d is None:
                d = declarations.get((db.casefold(), '*', str(col).casefold()))
            if d is None:
                continue
            a, b = family(d['declared_type']), family(str(typ))
            # Only text-versus-number is a positive. Numeric widths and
            # Boolean/integer encodings, and serialized collections, are excluded.
            if a not in ('text', 'number') or b not in ('text', 'number'):
                continue
            p = result['patterns']['description_catalog_type']
            p['eligible'] = True
            result['comparable_columns'].append({'database': db, 'table': table, 'column': col,
                                                'response_message': pair['response_message'],
                                                'declared_family': a, 'catalog_family': b})
            if a != b:
                p['witnesses'].append({**locator, 'object_offset': j, 'declaration': d,
                    'catalog_record': row, 'database': db, 'table': table, 'column': col,
                    'declared_family': a, 'catalog_family': b, 'preview': decoded['preview']})
        # Inspect data rows only, within each single tool response.
        groups = defaultdict(list)
        try:
            query_object = json.loads(sql)
        except (ValueError, TypeError):
            query_object = None
        mongo = isinstance(query_object, dict) and bool(query_object.get('collection'))
        for j, row in enumerate(rows):
            if not isinstance(row, dict) or not row:
                continue
            if ('column_name' in row and ('data_type' in row or 'column_type' in row)) or all(k in row for k in ('cid', 'name', 'type', 'pk')):
                continue
            ids = identifier_fields(row)
            if not ids:
                continue
            payload = {k: v for k, v in row.items() if not (mongo and k == '_id')}
            # Require a descriptive/value field in addition to an identifier.
            if not (set(payload) - set(ids)):
                continue
            groups[json_key(payload)].append((j, row, ids))
        qualifying_groups = []
        for group in groups.values():
            identity = source_identity(dataset, args, group[0][1])
            if identity is not None and (set(group[0][1]) - set(identity['identity_fields']) - {'_id'}):
                qualifying_groups.append((group, identity))
            elif len(group) > 1:
                result['excluded_projection_repetitions'].append({
                    **locator, 'object_offsets': [x[0] for x in group],
                    'fields': list(group[0][1]),
                    'reason': 'Source-row identity is absent or ambiguous; repeated projected values are not counted.'})
        # Override eligibility based on source identity, rather than a name
        # that may be merely a foreign key (e.g. business ID in review rows).
        if qualifying_groups:
            result['patterns']['repeated_keyed_payload']['eligible'] = True
            result['duplicate_responses_inspected'] += 1
        for group, identity in qualifying_groups:
            if len(group) < 2:
                continue
            p = result['patterns']['repeated_keyed_payload']
            p['witnesses'].append({**locator, 'object_offsets': [x[0] for x in group],
                'identifier_fields': identity['identity_fields'], 'source_identity': identity,
                'copies_decoded': len(group),
                'pair': [x[1] for x in group[:2]], 'preview': decoded['preview'],
                'complete_array': decoded['complete_array']})
    for p in result['patterns'].values():
        p['status'] = 'observed' if p['witnesses'] else ('not_observed_in_retained_evidence' if p['eligible'] else 'not_assessable')
    return result


def aggregate(records):
    summary = {}
    for name in PATTERNS:
        eligible = [r for r in records if r['patterns'][name]['eligible']]
        positive = [r for r in eligible if r['patterns'][name]['witnesses']]
        summary[name] = {'eligible_runs': len(eligible), 'observed_runs': len(positive),
                         'eligible_tasks': len({r['task'] for r in eligible}),
                         'observed_tasks': len({r['task'] for r in positive}),
                         'witnesses': sum(len(r['patterns'][name]['witnesses']) for r in positive),
                         'observed_runs_benchmark_accepted': sum(r['benchmark_accepted'] is True for r in positive)}
    return summary


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    records = [audit_run(p) for p in sorted(COHORT.glob('*/query*/trial*/final_agent.json'))]
    datasets = sorted({r['dataset'] for r in records})
    by_dataset = {}
    for ds in datasets:
        group = [r for r in records if r['dataset'] == ds]
        by_dataset[ds] = {'tasks': len({r['task'] for r in group}), 'runs': len(group),
                          'runs_with_messages': sum(r['message_count'] > 0 for r in group),
                          'patterns': aggregate(group)}
    tasks = []
    for task in sorted({r['task'] for r in records}):
        trials = [r for r in records if r['task'] == task]
        tasks.append({'task': task, 'runs': [r['run'] for r in trials],
                      'trials_with_messages': sum(r['message_count'] > 0 for r in trials),
                      'patterns': {p: {
                          'eligible_trials': [r['trial'] for r in trials if r['patterns'][p]['eligible']],
                          'observed_trials': [r['trial'] for r in trials if r['patterns'][p]['witnesses']],
                          'status': ('observed' if any(r['patterns'][p]['witnesses'] for r in trials)
                                     else 'not_observed_in_retained_evidence' if any(r['patterns'][p]['eligible'] for r in trials)
                                     else 'not_assessable')}
                          for p in PATTERNS},
                      'confirmed_anf': {p: 'not_determined' for p in ('ANF-1', 'ANF-2', 'ANF-3')}})
    summary = {'date': '2026-11-28', 'cohort': os.path.relpath(COHORT, ROOT),
               'inventory': {'tasks': len({r['task'] for r in records}), 'runs': len(records),
                             'datasets': len(datasets),
                             'runs_with_messages': sum(r['message_count'] > 0 for r in records),
                             'tasks_with_messages': len({r['task'] for r in records if r['message_count'] > 0}),
                             'runs_per_trial': dict(Counter(r['trial'] for r in records))},
               'patterns': aggregate(records), 'by_dataset': by_dataset,
               'excluded_projection_repeat_runs': sum(bool(r['excluded_projection_repetitions']) for r in records),
               'file_read_witness_builder_statuses': dict(Counter(
                   w['builder_status'] for r in records for w in r['patterns']['missing_file_read']['witnesses'])),
               'confirmed_anf_violations': {'ANF-1': None, 'ANF-2': None, 'ANF-3': None},
               'confirmed_status_meaning': 'Not determined: no formal violation rate or clean-run verdict is established by these proxy checks.',
               'definitions': {
                   'missing_file_read': 'An order-matched read_file response explicitly starts with a file-not-found error. A failed access is not a confirmed provenance orphan.',
                   'description_catalog_type': 'Explicit description and catalog for the same database, table and column differ between text and number families. Numeric widths, Boolean/integer encoding and serialized collections are excluded.',
                   'repeated_keyed_payload': 'Two complete objects in one query response match on every returned field except MongoDB storage _id. A declared source-identity rule must match the database/table, its key fields must be returned, and at least one additional field must be present. Ambiguous joins, unions, missing source keys, and FK-only review projections are excluded. This is still not a general semantic-equivalence test.',
                   'eligible': 'At least one corresponding operation or pair of explicit facts can be inspected. Visibility of one result does not imply completeness of the run.',
                   'task': 'Distinct dataset/query pair; counted once if any of its three trials has a visible witness.'},
               'limitations': [
                   'All 162 final snapshots are screened; absent messages or required evidence remain not assessable.',
                   'Only retained final_agent.json content is used; earlier-attempt sidecar logs and runtime files are not pooled into the snapshots.',
                   'Partial previews and compacted traces can hide further observations. No visible witness is not proof of absence.',
                   'A whole-record duplicate is a narrower test than general ANF semantic equivalence; legitimate projections or joins can repeat values.',
                   'Source type descriptions may use logical conventions rather than physical storage types; differences alone do not prove live contradictions.',
                   'The missing-file witnesses concern schema profiles: builder metadata reports timeout or no_profile, with no preceding matching write request in the retained trace. A lost previously retained provenance target is therefore not established.',
                   'No native lineage, revert, or explain tests are executed; cumulative lifecycle and retained-store conditions are not established.',
                   'Trials and shared source defects are correlated. This is a fixed local configuration, not an estimate for all DAB configurations.',
               ],
               'source_identity_rules': SOURCE_KEYS,
               'script': os.path.relpath(Path(__file__).resolve(), ROOT), 'script_sha256': digest(Path(__file__))}
    for name, value in [('summary.json', summary), ('runs.json', records), ('tasks.json', tasks)]:
        (OUT / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'inventory': summary['inventory'], 'patterns': summary['patterns'],
                      'by_dataset': by_dataset}, indent=2))


if __name__ == '__main__':
    main()
