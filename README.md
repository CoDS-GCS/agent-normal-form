# Data and audit scripts for "Agent Normal Form: A Semantic Substrate for Agent Data" (CIDR 2027)

| Folder | Source | Agent model | Used for |
|---|---|---|---|
| `bird-interact-anf-traces/` | BIRD-Interact-lite, 20 c-Interact + 20 a-Interact tasks | not disclosed | Table 2 (BIRD-Interact columns), Case 1, the `crypto_M_5` overwrite in Case 2, the injection repair in the discussion |
| `dab-anf-traces/` | DataAgentBench (DAB), 54 tasks × 3 runs (`exp25`), plus PATENTS query1 × 3 runs (`exp31`) | GLM-5.3-Flash | Table 2 (DAB column), Case 3, the AGNEWS and PATENTS observations in the discussion |
| `swegym-anf-case/` | One public SWE-Gym trajectory, fetched at pinned revisions (not redistributed) | third-party trajectory | Case 2 |

Each folder has its own README with contents, redactions, licenses, and checksums (`SHA256SUMS`).
The audit scripts need Python 3.9 or later; the BIRD-Interact and DAB scripts use only the standard
library. BIRD-Interact ground truth (solution SQL, test cases) is withheld; it can be requested from
the BIRD-Interact authors and joined by `instance_id`.

## Where each claim in Section 4 comes from

| Paper | Files | How to check |
|---|---|---|
| Table 2, BIRD-Interact columns | `bird-interact-anf-traces/` | `python audit/recompute_bird_interact.py` → `audit/evidence/table_counts.txt` |
| Table 2, DAB column | `dab-anf-traces/traces/` | `python audit/audit_dab_all_tasks.py && python audit/table_counts.py` → `evidence/table_counts.txt` |
| Case 1, `alien_3` | `bird-interact-anf-traces/c-interact/patience_3/sql_results_debug.jsonl`, line 3; `kb/alien/alien_kb.jsonl` | `knowledge_ambiguity[].deleted_knowledge` = 9; KB entries 32 and 53 list 9 in `children_knowledge`; `prediction_turn_1` asks for LIF; `prompt_turn_2` carries the user's formula; `pred_sqls` holds the final SQL. |
| Case 2, SWE-Gym | `swegym-anf-case/` | `python verify_swegym_case.py` (standardized steps 20–25) |
| Case 2, `crypto_M_5` overwrite | `bird-interact-anf-traces/a-interact/baseline/batch19.json`, record `crypto_M_5` | `tool_trajectory[5]`: accepted phase-1 `UPDATE … jsonb_set(…)` and the phase-2 follow-up; `[6]`–`[9]`: the four rejected phase-2 submissions. |
| Case 3, PATENTS | `dab-anf-traces/supplement/exp31_profile_3run/glm-5.3-flash/PATENTS/query1/` | Trial 1: `tool_calls.jsonl` line 23 (the record with `G06Q50/30` and `G06Q50/40`), `final_agent.json` `agent_state.messages[15]` (counting code) and `[21]` (EMA); `validation.jsonl` (rejected). Trial 2: `messages[14]` (per-record de-duplication); accepted. |
| Discussion, injection repair (5 a-Interact tasks) | `bird-interact-anf-traces/a-interact/intervention/` | printed under "Repair discussion" in `audit/evidence/table_counts.txt` |
| Discussion, AGNEWS de-duplication (25, 23, 20 of 111 vs. 16) | `dab-anf-traces/traces/glm-5.3-flash/agnews/query2/` | printed by `audit/table_counts.py` |
| Discussion, PATENTS `dateRevised` (string vs. `double precision`) | `dab-anf-traces/traces/glm-5.3-flash/PATENTS/query1/trial2/final_agent.json` | catalog query results and schema-profile reads in `agent_state.messages`; the run is accepted. |

## How the files map to the four kinds

The traces do not label data with the four kinds; the mapping below is how the paper reads them.
None of the cohorts reuses data across episodes, so no file holds Memory in the cross-episode sense.

| Kind | BIRD-Interact | DAB |
|---|---|---|
| Context | Task text, ambiguity annotations, and knowledge-base entries in the system prompts (`c-interact/*/system_interaction.jsonl`, `prompt_turn_N`); `kb/`; tool results in `a-interact` `tool_trajectory[].result` | Task prompt and database description at the start of `agent_state.messages`; tool results in later messages |
| Trace | Turn-by-turn records in `c-interact/*/*.jsonl`; `tool_trajectory` and `adk_events` in `a-interact/*.json` | `tool_calls.jsonl`, the full `agent_state.messages` log, `container_*.log` |
| State | Submitted SQL (`pred_sqls`, `submit_sql` calls) and the database it changes, with pass/fail status in `*_output_with_status.jsonl` and `phase1_passed`/`phase2_passed` | Files the agent writes (visible through its code in `agent_state.messages`, e.g. `counts.json` in Case 3), `final_result` |
| Memory | None persisted; Case 1 discusses a Memory unit the substrate could form from the user's formula | The schema profile the builder phase writes and the agent reads back (`builder_phase/`, `read_file` results), used in the `dateRevised` observation |
