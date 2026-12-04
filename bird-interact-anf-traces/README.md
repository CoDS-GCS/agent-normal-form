# BIRD-Interact-lite agent traces for the ANF case study

Agent trajectories collected on BIRD-Interact-lite and used in Section 4 of
"Agent Normal Form: A Semantic Substrate for Agent Data" (CIDR 2027).

## Contents

| Path | Setting | Tasks | Notes |
|---|---|---|---|
| `a-interact/baseline/smoke.json`, `batch19.json` | a-Interact (autonomous, ADK agent) | 20 | Per task: `tool_trajectory`, `adk_events`, `final_response`, phase-1/phase-2 outcome, budget use. Aggregate: phase 1 10/20, phase 2 7/20. Token-usage metadata is removed from `adk_events`. |
| `a-interact/baseline/db_environment.log` | a-Interact | 20 | Database environment log. |
| `a-interact/intervention/results.json`, `results_direct.json` | a-Interact, knowledge injection | 5 | Same tasks re-run with the missing knowledge definitions injected (`interventions.json`, taken verbatim from the public BIRD-Interact knowledge base). |
| `c-interact/patience_3/*.jsonl` | c-Interact (conversational), patience 3 | 20 | One line per task per pipeline stage: system/user-simulator turns, predicted SQL, execution status. |
| `kb/<db>/<db>_kb.jsonl`, `kb/SOURCE` | | | The 18 knowledge bases the tasks use, unmodified from `birdsql/bird-interact-lite` at the commit in `kb/SOURCE`. |
| `audit/recompute_bird_interact.py`, `audit/evidence/` | | | Script that recomputes every BIRD-Interact number of the ANF table and the repair discussion; its JSON evidence and printed output. |
| `task_ids.json` | | | Instance IDs per run. |
| `instrumentation/bird-interact.patch` | | | Our changes to the BIRD-Interact ADK code (knowledge injection, usage logging, ADK event serialization). Apply on top of `instrumentation/BASE_COMMIT`. Our model-endpoint configuration is not included; set the model through BIRD-Interact's own configuration. |
| `sanitize_report.json`, `SHA256SUMS` | | | Redaction report and checksums. |

Model: the system agent and the user simulator use the same LLM in both settings. Its identity is not
disclosed in this release; model names, endpoint configuration, and token-usage records have been removed.

## Recomputing the ANF numbers

```
python audit/recompute_bird_interact.py
```

Python 3.9 or later, standard library only. The script reads only files in this folder and writes
`audit/evidence/bird_interact.json` (per-task evidence) and prints the counts; the shipped
`audit/evidence/table_counts.txt` is that printout. It uses no ground truth and runs no SQL. Pass/fail
comes from the recorded evaluation status. All rules are deterministic:

- **ANF-1.** An entry depends on another if it lists it in `children_knowledge`, cites it as `#N`,
  or names it in its definition (full name of 8+ characters, or a parenthesized acronym on a word
  boundary). c-Interact: a visible entry depends on an entry removed by
  `knowledge_ambiguity[].deleted_knowledge`. a-Interact: an entry the agent fetched (or, in the
  intervention runs, had injected) depends on one it neither fetched nor had injected. An acronym
  the parent entry itself carries is not counted as a reference to another entry with that acronym.
- **ANF-1 repair in c-Interact.** A removed entry counts as supplied by the user simulator if a
  non-refusal user turn names it. A second, looser rule also accepts turns that state all of its
  numeric constants and quoted literals. Both are reported.
- **ANF-2, c-Interact.** Thresholds, backticked identifiers and formulas stated by the user
  simulator are extracted and checked lexically against the SQL. Three lexical misses that a reading
  of the SQL shows to be honored are listed with reasons in `ADJUDICATED_CLAIMS`; counts are reported
  before and after. The check runs against both the final submission and the last SQL the agent wrote.
- **ANF-2, a-Interact.** The accepted phase-1 SQL runs UPDATE (on a column it did not itself add),
  DELETE, TRUNCATE or DROP TABLE, and no phase-1 submission keeps the old values
  (RETURNING, INSERT INTO, CREATE TABLE ... AS, SELECT ... INTO). Failure is counted on phase 2.
- **ANF-3.** Two KB entries are duplicates if they share a concept key (trailing acronym, else name)
  and the same normalized formula. This finds alien 4/51 (BFR) and fake 74/77 (High-Activity
  Account). c-Interact: both members are in the prompt. a-Interact: both names appear in the
  `knowledge_names` list, or the agent fetched the same entry twice. The environment keys the KB by
  name, so fake 74 is shadowed by 77 and never listed.

## Ground truth is removed

BIRD-Interact withholds ground-truth SQL and test cases from its public release to avoid
contamination. To respect that, every occurrence has been replaced with
`[REDACTED: ground truth, available from the BIRD-Interact authors on request]`:

- the `sol_sql`, `test_cases`, and `external_knowledge` fields, top-level and inside `follow_up`;
- the `# Ground-truth SQL:` and `# Ground-truth SQL Segments:` sections of the user-simulator prompts;
- follow-up `preprocess_sql`, which replays the phase-1 ground-truth SQL;
- ground-truth queries echoed in evaluation logs (`error_msg`); the agent's own queries are kept;
- the SQL fragment inside the user simulator's stage-1 action `unlabeled("...")`, which the simulator
  copies from the ground-truth SQL. Its stage-2 natural-language reply, which is what the agent
  receives, is kept.

Remaining overlap with the ground truth occurs only where it is unavoidable: in the
`sql_snippet` entries of the ambiguity annotations, which are part of the public BIRD-Interact
data, and in SQL the agent itself wrote (correct predictions match the reference).
Ground truth can be requested from the BIRD-Interact authors (see their README) and joined by
`instance_id`.

## Source and license

Tasks, schemas, and knowledge bases come from BIRD-Interact
(https://github.com/bird-bench/BIRD-Interact), released under CC BY-SA 4.0.
These traces and the bundled `kb/` files are a derivative work and are released under the same
license, CC BY-SA 4.0. The audit script is released under the MIT license.

Please cite BIRD-Interact together with our paper when using these traces.
