# SWE-Gym trajectory for the ANF case study

Section 4, Case 2 of "Agent Normal Form: A Semantic Substrate for Agent Data" (CIDR 2027) audits one
public trajectory: task `getmoto__moto-7646` from
[SWE-Gym/OpenHands-Sampled-Trajectories](https://huggingface.co/datasets/SWE-Gym/OpenHands-Sampled-Trajectories),
converted with the [Agent Data Protocol](https://github.com/neulab/agent-data-protocol) (ADP).
We did not collect this trajectory, and we do not redistribute it. `verify_swegym_case.py` fetches it,
and the ADP converter, at pinned revisions and re-derives every fact the paper states.

```
pip install pyarrow "pydantic>=2"
python verify_swegym_case.py            # downloads ~150 MB into ./cache on first run
```

| Pinned input | Revision | Check |
|---|---|---|
| `data/train.raw-00002-of-00003.parquet` | dataset commit `baf3a4e4bff5` | SHA-256 of the shard |
| shard row 409 (global row 4446) | | SHA-256 of the row's canonical JSON |
| ADP `schema/atif.py`, `scripts/raw_to_atif_common.py`, `scripts/atif_to_std_common.py` | ADP commit `040a279b46b2` | git blob SHA of each file |

The script prints one PASS/FAIL line per fact and exits non-zero if any check fails. It also maps
the raw messages to ADP's standardized steps; the sequence the paper describes is steps 20–25:

| Step | Event |
|---|---|
| 20 | The agent edits `moto/dynamodb/parsing/executors.py`. |
| 21 | The reproduction test passes. |
| 22 | The agent declares the fix complete. |
| 23 | The follow-up prompt asks it to continue or finish; it does not ask for a rollback. |
| 24 | The agent calls `undo_edit`; the tool confirms the file is restored. |
| 25 | The agent repeats its success claim and calls `finish` without retesting. |

The converted trajectory is written to `cache/out/moto-7646-adp-std.json`; it passes ATIF-v1.7
validation and keeps the evaluation result (`resolved=false`, target test
`test_delete_non_existing_item` fails). Nothing from the trajectory is executed.

The script is released under the MIT license. The trajectory remains under the license of its source
dataset.
