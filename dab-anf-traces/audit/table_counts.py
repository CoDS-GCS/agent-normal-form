#!/usr/bin/env python3
"""Print the DAB numbers of the ANF table and the AGNEWS repair discussion.

Run `python audit/audit_dab_all_tasks.py` first (it writes evidence/), then

    python audit/table_counts.py

Table rule (per task, over its three runs):
  assessable  = at least one run allows the check (pattern status != not_assessable)
  violating   = at least one run shows a witness
  failing     = at least one violating run is rejected by DAB's validator
"""
import json
import re
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / 'evidence' / 'runs.json'
COHORT = ROOT / 'traces' / 'glm-5.3-flash'
LEVELS = [('ANF-1', 'missing_file_read', 'read a schema summary that was never written'),
          ('ANF-2', 'description_catalog_type', 'see a column type in the description that differs from the database'),
          ('ANF-3', 'repeated_keyed_payload', 'get the same record more than once in one query result')]

# Counters the agent itself printed after de-duplicating the AGNEWS query2 articles by article_id.
UNIQUE_KEYS = ('n_unique', 'total_unique', 'unique_articles')
RAW_KEYS = ('rows_returned', 'mongo_rows_raw')


def table(runs):
    tasks = {}
    for r in runs:
        tasks.setdefault(r['task'], []).append(r)
    out = {'runs': len(runs), 'runs_accepted': sum(r['benchmark_accepted'] for r in runs), 'tasks': len(tasks)}
    for level, pattern, _ in LEVELS:
        assessable, violating, failing = [], [], []
        for task, trials in sorted(tasks.items()):
            if any(r['patterns'][pattern]['status'] != 'not_assessable' for r in trials):
                assessable.append(task)
            observed = [r for r in trials if r['patterns'][pattern]['witnesses']]
            if observed:
                violating.append(task)
                if any(not r['benchmark_accepted'] for r in observed):
                    failing.append(task)
        out[level] = {'pattern': pattern, 'assessable': len(assessable), 'violating': violating, 'failing': failing}
    return out


def logged_counts(text, keys):
    return [int(m.group(2)) for m in re.finditer(r'\\?"(%s)\\?":\s*\\?"?(\d+)' % '|'.join(keys), text)]


def agnews_q2():
    rows = []
    for trial in sorted((COHORT / 'agnews' / 'query2').glob('trial*')):
        run = json.loads((trial / 'final_agent.json').read_text())
        tool_text = [m.get('content', '') for m in run['agent_state']['messages'] if m.get('type', m.get('role')) == 'tool']
        unique = [n for t in tool_text for n in logged_counts(t, UNIQUE_KEYS)]
        raw = [n for t in tool_text for n in logged_counts(t, RAW_KEYS)]
        expected = 111
        final = str(run['final_result']).strip()
        frac = Fraction(*map(int, final.split('/'))) if '/' in final else Fraction(final).limit_denominator(1000)
        gt = Fraction(str(run['ground_truth'])).limit_denominator(1000)
        rows.append({'run': trial.name, 'logged_unique_counts': unique, 'logged_raw_row_counts': raw,
                     'final_result': final, 'answer_articles': frac * expected,
                     'ground_truth_articles': gt * expected, 'is_valid': run['is_valid']})
    return rows


def main():
    runs = json.loads(RUNS.read_text())
    t = table(runs)
    print(f"DAB, GLM-5.3-Flash: {t['tasks']} tasks, {t['runs']} runs, {t['runs_accepted']}/{t['runs']} accepted")
    for level, _, text in LEVELS:
        c = t[level]
        n, a, f = len(c['violating']), c['assessable'], len(c['failing'])
        print(f"  {level}: {n}/{a} ({round(100 * n / a)}%) {text}; {f} of these {n} fail")
        print(f"         violating {c['violating']}\n         failing   {c['failing']}")
    print('\nAGNEWS query2 (agent-logged de-duplication checks; results are stored as 2500-char previews,')
    print('so coverage is read from the counters the agent printed, not recomputed from raw rows)')
    for r in agnews_q2():
        print(f"  {r['run']}: unique {r['logged_unique_counts']}, raw rows {r['logged_raw_row_counts']}, "
              f"answer {r['final_result']} = {r['answer_articles']}/111, "
              f"ground truth {r['ground_truth_articles']}/111, valid {r['is_valid']}")


if __name__ == '__main__':
    main()
