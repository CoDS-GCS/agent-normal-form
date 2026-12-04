"""Count visible case-related witnesses in a fixed local DAB cohort.

Read-only with respect to source experiments. Does not execute agent code,
query databases, infer ANF compliance, or count lexical hits as violations.
"""
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get('DAB_TRACES', ROOT / 'traces'))
COHORT = BASE / 'glm-5.3-flash'
OUT = ROOT / 'evidence/dab-frequency-20261128'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def decode_query_result(message):
    """Decode full JSON results or only complete objects in array previews."""
    try:
        envelope = json.loads(message.get('content', ''))
    except (TypeError, ValueError):
        return None
    if not isinstance(envelope, dict):
        return None
    body = envelope.get('message', '')
    if not isinstance(body, str) or 'The tool query_db was executed successfully.' not in body:
        return None
    marker = next((m for m in ('The result is:\n', 'of the result is:\n') if m in body), None)
    if marker is None:
        return None
    raw = body.split(marker, 1)[1].strip()
    preview = 'The preview (' in body
    try:
        value = json.loads(raw)
        return {'rows': value, 'preview': preview, 'complete_array': True}
    except ValueError:
        pass
    if not raw.startswith('['):
        return {'rows': [], 'preview': preview, 'complete_array': False}
    decoder = json.JSONDecoder()
    pos, rows = 1, []
    while pos < len(raw):
        while pos < len(raw) and raw[pos] in ', \r\n\t':
            pos += 1
        try:
            value, pos = decoder.raw_decode(raw, pos)
        except ValueError:
            break
        rows.append(value)
    return {'rows': rows, 'preview': preview, 'complete_array': False}


def audit_run(path, data):
    ms = data.get('agent_state', {}).get('messages', [])
    dataset, query, trial = path.parts[-4:-1]
    record = {
        'run': str(path.parent.relative_to(BASE)), 'source': str(path),
        'sha256': digest(path), 'dataset': dataset, 'task': f'{dataset}/{query}',
        'trial': trial, 'message_count': len(ms), 'benchmark_accepted': data.get('is_valid'),
        'eligible': False, 'visible_witness': False, 'evidence': [],
        'message_indices_are_zero_based': True,
    }
    if not ms:
        record['exclusion'] = 'No retained messages.'
        return record
    descriptions = []
    if dataset == 'PATENTS':
        for i, m in enumerate(ms):
            s = m.get('content', '')
            if m.get('role') == 'human' and isinstance(s, str):
                match = re.search(r'dateRevised\s*\(str\)[^\n]*', s)
                if match:
                    descriptions.append({'message': i, 'text': match.group(0)})
    pending_calls = []
    response_count = 0
    for i, m in enumerate(ms):
        if m.get('role') == 'ai' and m.get('tool_calls'):
            pending_calls = [c for c in m['tool_calls'] if c.get('name') == 'query_db']
        if m.get('role') != 'tool':
            continue
        result = decode_query_result(m)
        if result is None or not isinstance(result['rows'], list):
            continue
        rows = result['rows']
        if dataset == 'PATENTS':
            columns = [r for r in rows if isinstance(r, dict)
                       and r.get('column_name') == 'dateRevised' and 'data_type' in r]
            # A catalog result must be accompanied by a recorded query for this table.
            queries = [c for c in pending_calls if
                       'information_schema.columns' in c.get('args', {}).get('query', '')
                       and 'cpc_definition' in c.get('args', {}).get('query', '')]
            if columns and descriptions and queries:
                record['eligible'] = True
                for col in columns:
                    if col['data_type'] == 'double precision':
                        record['evidence'].append({
                            'message': i, 'catalog_record': col,
                            'description_messages': descriptions,
                            'descriptions_repeated_after_catalog': [x['message'] for x in descriptions if x['message'] > i],
                            'preceding_query_batch_candidates': queries,
                            'preview': result['preview'],
                        })
        elif dataset == 'agnews':
            articles = [(j, r) for j, r in enumerate(rows) if isinstance(r, dict)
                        and all(k in r for k in ('article_id', 'title', 'description'))]
            if not articles:
                continue
            queries = []
            for call in pending_calls:
                args = call.get('args', {})
                try:
                    q = json.loads(args.get('query', ''))
                except (TypeError, ValueError):
                    continue
                if args.get('db_name') == 'articles_database' and q.get('collection') == 'articles':
                    queries.append(call)
            if not queries:
                continue
            record['eligible'] = True
            response_count += 1
            groups = defaultdict(list)
            for j, row in articles:
                # Same business identifier and exact title AND description.
                # Storage _id is deliberately excluded; no semantic guessing.
                key = (str(row['article_id']), row['title'], row['description'])
                groups[key].append((j, row))
            for group in groups.values():
                if len(group) < 2:
                    continue
                record['evidence'].append({
                    'message': i, 'article_id': str(group[0][1]['article_id']),
                    'pair_object_offsets_zero_based': [j for j, _ in group[:2]],
                    'pair': [r for _, r in group[:2]],
                    'copies_in_decoded_response': len(group),
                    'preview': result['preview'], 'complete_array': result['complete_array'],
                    'preceding_query_batch_candidates': queries,
                })
    record['visible_witness'] = bool(record['evidence'])
    if dataset == 'agnews':
        record['inspectable_article_responses'] = response_count
    if not record['eligible']:
        record['exclusion'] = 'Required direct query-result evidence is not retained; summaries alone are excluded.'
    return record


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    inventory, records = [], []
    for path in sorted(COHORT.glob('*/query*/trial*/final_agent.json')):
        data = json.loads(path.read_text())
        ms = data.get('agent_state', {}).get('messages', [])
        dataset, query, trial = path.parts[-4:-1]
        inventory.append({'source': str(path), 'sha256': digest(path),
                          'dataset': dataset, 'task': f'{dataset}/{query}', 'trial': trial,
                          'message_count': len(ms), 'benchmark_accepted': data.get('is_valid')})
        if dataset in ('PATENTS', 'agnews'):
            records.append(audit_run(path, data))
    stats = {}
    for ds in ('PATENTS', 'agnews'):
        group = [r for r in records if r['dataset'] == ds]
        eligible = [r for r in group if r['eligible']]
        positive = [r for r in eligible if r['visible_witness']]
        stats[ds] = {
            'retained_result_records': len(group),
            'runs_with_messages': sum(r['message_count'] > 0 for r in group),
            'eligible_runs': len(eligible), 'runs_with_visible_witness': len(positive),
            'eligible_tasks': len({r['task'] for r in eligible}),
            'tasks_with_visible_witness': len({r['task'] for r in positive}),
            'benchmark_accepted_witness_runs': sum(r['benchmark_accepted'] is True for r in positive),
            'witness_runs': [r['run'] for r in positive],
            'excluded_runs': [r['run'] for r in group if not r['eligible']],
        }
    summary = {
        'date': '2026-11-28', 'cohort': str(COHORT),
        'selection': 'PATENTS and AGNEWS selected retrospectively to check recurrence of D1 and D3 patterns in their source configuration; not random or benchmark-wide.',
        'inventory': {'result_records': len(inventory),
                      'distinct_tasks': len({r['task'] for r in inventory}),
                      'runs_with_messages': sum(r['message_count'] > 0 for r in inventory),
                      'runs_without_messages': sum(r['message_count'] == 0 for r in inventory),
                      'runs_per_trial': dict(Counter(r['trial'] for r in inventory))},
        'metrics': stats,
        'definitions': {
            'PATENTS': 'A retained user description states cpc_definition.dateRevised (str), while a successful catalog query reports double precision. The description is also supplied again after the catalog response in all counted runs.',
            'agnews': 'At least two complete objects within one successful articles query response or its preview share article_id and identical title and description. Different MongoDB _id values do not change the article identity.',
            'eligible_runs': 'PATENTS requires both original description and direct catalog evidence. AGNEWS requires directly decodable article objects in at least one response. Missing or partial evidence is not classified as a clean run.',
            'tasks': 'Unique (dataset, query) pairs with at least one eligible trial; a task is positive if any eligible trial has a witness. Repeated trials are not independent tasks.',
        },
        'limitations': [
            'These are visible-witness counts for selected case-related patterns, not formal ANF violation rates.',
            'No ANF-1 denominator is established: unresolved retained-store provenance is not audited.',
            'The catalog difference does not establish simultaneously live conflicting assertions or missing supersession.',
            'The duplicate-content check does not certify the ANF-1/2 prerequisites of cumulative ANF-3.',
            'Partial previews can miss duplicates; absence of a visible witness is not proof of absence.',
            'Repeated PATENTS witnesses concern the same column; counts measure affected runs/tasks, not independent root causes.',
            'No runtime was rerun, no cached source file was assumed available, and no ANF repair effect was measured.',
        ],
        'script': str(Path(__file__).resolve()), 'script_sha256': digest(Path(__file__)),
    }
    for name, obj in [('summary.json', summary), ('run-inventory.json', inventory), ('witnesses.json', records)]:
        (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'inventory': summary['inventory'], 'metrics': stats}, indent=2))


if __name__ == '__main__':
    main()
