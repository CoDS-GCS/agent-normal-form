# DAB agent traces for the ANF case study

Agent trajectories collected on the Data Agent Benchmark (DAB) and used in Section 4 of
"Agent Normal Form: A Semantic Substrate for Agent Data" (CIDR 2027).

## Contents

| Path | Notes |
|---|---|
| `traces/glm-5.3-flash/<dataset>/<query>/trial{0,1,2}/final_agent.json` | One run: task, settings, `agent_state.messages` (full message log), `final_result`, `is_valid`, `ground_truth`, token usage, schema-profile builder status. |
| `traces/.../tool_calls.jsonl` | Tool calls issued by the agent; `builder_phase/tool_calls.jsonl` holds the calls of the schema-profile builder that runs before the agent. |
| `traces/.../validation.jsonl` | Output of DAB's `validate.py` for the run. |
| `traces/.../container_stdout.log`, `container_stderr.log` | Container logs (database startup, harness messages, LLM retries). Four runs also have `container_stdout_wallkill.log`, captured after a wall-clock kill. |
| `traces/glm-5.3-flash/summary*.json` | Per-trial and pooled pass rates. |
| `supplement/exp31_profile_3run/glm-5.3-flash/PATENTS/query1/trial{0,1,2}/` | Three runs of `PATENTS/query1` under a second configuration, used for the PATENTS duplication case in Section 4. Same files as above, without `builder_phase/`. See below. |
| `audit/`, `evidence/` | Scripts and output of the log scan behind the DAB column of the ANF table (`summary.json`, `runs.json`, `tasks.json`, `table_counts.txt`). See below. |
| `ground_truth_provenance.json`, `sanitize_report.json`, `SHA256SUMS` | Ground-truth provenance, redaction report, checksums. |

Setup (the cohort the paper calls `exp25`): 54 tasks over 12 DAB datasets, three trials each (162 runs), GLM-5.3-Flash agent, task
hints enabled (`db_description_withhint.txt`), at most 100 iterations. 159 of the 162 runs
retain their full message log; 120 of the 162 are accepted by DAB's validators.

## Recomputing the ANF numbers

From this folder (Python 3.9 or later, standard library only):

```
python audit/audit_dab_all_tasks.py   # traces/ -> evidence/{summary,runs,tasks}.json
python audit/table_counts.py          # evidence/runs.json -> table cells (= evidence/table_counts.txt)
```

The first script reads only `final_agent.json` and never executes agent code or queries a database.
Its regenerated JSON matches the shipped files except that the shipped files show paths relative to
this folder. Pattern definitions are in `summary.json` under `definitions`:

| ANF level | Pattern | Witness |
|---|---|---|
| ANF-1 | `missing_file_read` | A `read_file` of a schema profile returns file-not-found; the profile builder reports timeout or no profile. |
| ANF-2 | `description_catalog_type` | The database description and the catalog give the same column a text type in one and a numeric type in the other. |
| ANF-3 | `repeated_keyed_payload` | Two objects in one query result agree on every returned field except MongoDB `_id`, including the declared source key. |

`table_counts.py` counts per task over its three runs. A task is assessable if any run allows the
check, violating if any run shows a witness, and failing if a violating run is rejected by DAB's
validator. The counts are lower bounds: results are stored as 2500-character previews, so
witnesses past the preview are not seen.

`table_counts.py` also prints the AGNEWS `query2` numbers used in the repair discussion. Raw query
results are only previews, so the de-duplicated coverage is taken from the counters the agent
printed after de-duplicating by `article_id` (`n_unique`, `total_unique`, `unique_articles`), and the
answer from `final_result`.

## Supplement: PATENTS query1 under a second configuration

`supplement/exp31_profile_3run/` holds the three runs of `PATENTS/query1` that the PATENTS
duplication case in Section 4 describes. They come from a separate 54-task, three-trial run with the
same agent (GLM-5.3-Flash), task hints, and 100-iteration limit as `traces/`, but a different harness
configuration: no schema-profile builder, a shorter prompt (`prompt_profile: exp30_lean` in
`final_agent.json`), and a `list_db` tool that returns each table's column names and two sample rows.
Trials 0 and 2 are accepted by DAB's validator; trial 1 is rejected (`Missing CPC code: A61H`).
The `trial1` directory here is a different run from `traces/glm-5.3-flash/PATENTS/query1/trial1`.

Where to look:
- Trial 1, `tool_calls.jsonl` line 23 (1-based): the `publicationinfo` query at `OFFSET 160000`. Its
  first row (`rid` 160001, filed 24 October 2019) has primary codes `G06Q50/30` and `G06Q50/40`.
- Trial 1, `final_agent.json` `agent_state.messages[15]`: counting code that increments a subclass
  once per distinct primary code and saves `counts.json`; `messages[21]` loads it for the EMA.
- Trial 2, `agent_state.messages[14]`: counting code that collects each patent's subclasses in a set
  before counting.

The supplement is not part of the ANF table. The audit scripts read only `traces/`, and the 162-run
totals above exclude it.

## Ground truth

The `ground_truth` fields are kept. DAB publishes them in its repository
(`query_<dataset>/<query>/ground_truth.csv`), and every value here matches that file at DAB
commit `f13e270` (2026-11-20). The supplement runs carry the same `PATENTS/query1` ground truth. DAB revises validators and ground truths over time (see the DAB
README), so re-validate against the current DAB release before comparing pass rates.

## Redactions

- API-key identifiers in LLM rate-limit messages: `api_key: [REDACTED]`.
- Address of our LLM gateway: `LLM-GATEWAY-REDACTED`.
- Local file paths in the audit output are made relative.

Paths such as `/opt/DataAgentBench/...` are paths inside the evaluation container and are kept.
`sanitize_report.json` lists every changed file with the SHA-256 of its original.

## Source and license

Tasks, databases, and ground truth come from DAB (https://github.com/ucbepic/DataAgentBench).
DAB releases its code under the MIT license and its transformed datasets for research use only,
consistent with the licenses of their underlying sources. These traces contain query results
drawn from those datasets, so they are released under the same terms: **research use only**,
subject to the licenses of the underlying sources. The audit scripts are released under the MIT license.

Please cite DAB together with our paper when using these traces.
