"""Re-derive the SWE-Gym case (Section 4, Case 2) from public sources at pinned revisions.

Downloads one parquet shard of SWE-Gym/OpenHands-Sampled-Trajectories and three files of the
Agent Data Protocol (ADP) converter, checks every download against a pinned hash, selects the
trajectory by position and content hash, checks each fact the paper states, and re-runs ADP's
conversion and ATIF schema validation. Nothing is executed from the trajectory itself.

    pip install pyarrow "pydantic>=2"
    python verify_swegym_case.py [--cache-dir DIR]
"""
import argparse
import hashlib
import importlib.util
import json
import re
import sys
import types
import urllib.request
from pathlib import Path

import pyarrow.parquet as pq

SOURCE_REPO = "SWE-Gym/OpenHands-Sampled-Trajectories"
SOURCE_REV = "baf3a4e4bff514d48ddc08a93a2ade5c126212c7"
SHARD = "data/train.raw-00002-of-00003.parquet"
SHARD_SHA256 = "1e388384f0dbf65421b53ef37d4f92c10e1e458f597bf61326fa047b8e21b597"
SHARD_ROW = 409                 # zero-based row within the shard
GLOBAL_ROW = 4446               # zero-based row over the three shards (shards 0 and 1 hold 4037 rows)
OCCURRENCE = 1                  # ADP suffixes repeated instance ids by occurrence: getmoto__moto-7646_1
ROW_SHA256 = "e161ec00885ba3f3f8e881be973fe4f478325c68b500163e77685967a6499d91"
INSTANCE = "getmoto__moto-7646"

ADP_REPO = "neulab/agent-data-protocol"
ADP_REV = "040a279b46b2388ae42b43449f8645b9781c7bf7"
ADP_FILES = {   # path -> git blob sha at ADP_REV
    "schema/atif.py": "6b68ac5ee9d54cb4f39f4963f19d6025c7009bae",
    "scripts/raw_to_atif_common.py": "4dc7b3ffa4ab98c35da3044b3744cb55447da2cf",
    "scripts/atif_to_std_common.py": "55c9d0359f345b031d5362c0812bb38f0ace288d",
}
UA = {"User-Agent": "anf-case-verifier/1.0"}


def fetch(url: str, dest: Path) -> Path:
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}", file=sys.stderr)
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA)) as r, open(dest.with_suffix(".part"), "wb") as w:
            while chunk := r.read(1 << 20):
                w.write(chunk)
        dest.with_suffix(".part").rename(dest)
    return dest


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache-dir", type=Path, default=Path(__file__).resolve().parent / "cache")
    cache = ap.parse_args().cache_dir

    shard = fetch(f"https://huggingface.co/datasets/{SOURCE_REPO}/resolve/{SOURCE_REV}/{SHARD}",
                  cache / "swegym" / Path(SHARD).name)
    assert hashlib.sha256(shard.read_bytes()).hexdigest() == SHARD_SHA256, "shard hash mismatch"
    adp = {}
    for path, blob in ADP_FILES.items():
        local = fetch(f"https://raw.githubusercontent.com/{ADP_REPO}/{ADP_REV}/{path}", cache / "adp" / path)
        assert git_blob_sha(local.read_bytes()) == blob, f"ADP file mismatch: {path}"
        adp[path] = local

    row, n = None, 0
    for batch in pq.ParquetFile(shard).iter_batches(batch_size=64):
        rows = batch.to_pylist()
        if n + len(rows) > SHARD_ROW:
            row = rows[SHARD_ROW - n]
            break
        n += len(rows)
    assert hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest() == ROW_SHA256
    assert row["instance_id"] == INSTANCE and row["resolved"] is False
    ms = row["messages"]
    assert len(ms) == 45

    def args(i):
        return json.loads(ms[i]["tool_calls"][0]["function"]["arguments"])

    def file_text(i):
        return "\n".join(m.group(1) for line in ms[i]["content"].splitlines() if (m := re.match(r"\s*\d+\t(.*)$", line)))

    target = "/workspace/getmoto__moto__5.0/moto/dynamodb/parsing/executors.py"
    fix = "except (KeyError, ValueError, ProvidedKeyDoesNotExist):"
    checks = {
        "task: update removes a user from a missing users field, record must stay unchanged":
            "karl" in ms[1]["content"] and "users" in ms[1]["content"],
        "reproduction fails before the edit (ValidationException, 1 failed)":
            "1 failed" in ms[17]["content"],
        "agent edits executors.py": args(36)["path"] == target and args(36)["command"] == "str_replace" and fix in ms[37]["content"],
        "reproduction passes after the edit": "1 passed" in ms[39]["content"] and "FAILED" not in ms[39]["content"],
        "agent declares the fix complete": "test has passed successfully" in ms[40]["content"],
        "follow-up asks to continue or finish, no rollback requested":
            "continue" in ms[41]["content"].lower() and "undo" not in ms[41]["content"].lower() and "revert" not in ms[41]["content"].lower(),
        "agent calls undo_edit on executors.py": args(42) == {"command": "undo_edit", "path": target},
        "tool confirms the fix is removed (file equals pre-edit view)":
            "undone successfully" in ms[43]["content"] and file_text(35) == file_text(43) and fix not in file_text(43),
        "agent repeats its success claim and finishes without retesting":
            "successfully implemented and verified" in ms[44]["content"]
            and [t["function"]["name"] for t in ms[44]["tool_calls"]] == ["finish"],
        "submission holds only the reproduction script":
            re.findall(r"^diff --git a/(.*?) b/", row["test_result"]["git_patch"], re.M) == ["reproduce_error.py"],
        "target test fails, resolved=false":
            "FAILED tests/test_dynamodb/test_dynamodb_update_expressions.py::test_delete_non_existing_item" in row["test_result"]["test_output"]
            and row["test_result"]["report"]["resolved"] is False,
    }

    for name in ("schema", "scripts"):
        pkg = types.ModuleType(name)
        pkg.__path__ = []
        sys.modules[name] = pkg
    schema = load_module("schema.atif", adp["schema/atif.py"])
    converter = load_module("scripts.raw_to_atif_common", adp["scripts/raw_to_atif_common.py"])
    normalizer = load_module("scripts.atif_to_std_common", adp["scripts/atif_to_std_common.py"])
    extracted = dict(row, instance_id=f"{row['instance_id']}_{OCCURRENCE}")
    atif = converter.trajectory_from_record(extracted, GLOBAL_ROW, "swe-gym_openhands_sampled_trajectories")
    std = normalizer.standardize_tools(schema.normalize_atif_trajectory(atif))
    schema.ATIFTrajectory.model_validate(std.model_dump())
    checks["ADP conversion passes ATIF schema validation"] = std.schema_version == "ATIF-v1.7"
    checks["ADP preserves the evaluation result"] = std.extra["raw"]["test_result"] == row["test_result"]

    mapping = {}
    for i in (17, 36, 39, 40, 41, 42, 43, 44):
        hits = set()
        for step in std.steps:
            texts = [schema.content_to_text(step.message)]
            if step.observation:
                texts += [schema.content_to_text(r.content) for r in step.observation.results]
            if ms[i].get("content") and ms[i]["content"].strip() in [x.strip() for x in texts]:
                hits.add(step.step_id)
            if ms[i].get("tool_calls") and any(c.tool_call_id == ms[i]["tool_calls"][0]["id"] for c in step.tool_calls or []):
                hits.add(step.step_id)
        mapping[i] = sorted(hits)

    out = cache / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "moto-7646-adp-std.json").write_text(std.model_dump_json(exclude_none=True, indent=2) + "\n")
    print(f"trajectory {std.trajectory_id}: {len(std.steps)} standardized steps, {std.schema_version}")
    print("raw message -> standardized step:", mapping)
    for name, ok in checks.items():
        print(("PASS " if ok else "FAIL ") + name)
    sys.exit(0 if all(checks.values()) else 1)


if __name__ == "__main__":
    main()
