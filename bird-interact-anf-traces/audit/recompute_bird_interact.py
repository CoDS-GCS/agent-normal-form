#!/usr/bin/env python3
"""Recompute the BIRD-Interact numbers of the ANF table and the repair discussion.

Reads only files in this release (traces + bundled knowledge bases) and writes
audit/evidence/bird_interact.json. Run from anywhere:

    python audit/recompute_bird_interact.py [--kb-root PATH]

Every rule is deterministic. Where a lexical check needs a human reading, the
decision is listed in ADJUDICATED_CLAIMS with its reason, and counts are reported
both before and after it.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any

RELEASE = Path(__file__).resolve().parents[1]
C_DIR = "c-interact/patience_3"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


KB_ROOT = RELEASE / "kb"


@lru_cache(maxsize=None)
def load_kb(db: str) -> dict[int, dict[str, Any]]:
    return {int(e["id"]): e for e in load_jsonl(KB_ROOT / db / f"{db}_kb.jsonl")}


# ---------------------------------------------------------------------------
# Knowledge references (same rules for c-Interact and a-Interact)
# ---------------------------------------------------------------------------

def aliases(entry: dict[str, Any]) -> set[str]:
    name = str(entry.get("knowledge", "")).strip()
    result = {name.lower()} if name else set()
    result.update(v.lower() for v in re.findall(r"\(([A-Z][A-Z0-9_-]{2,})\)", name))
    if re.fullmatch(r"[A-Z][A-Z0-9_-]{2,}", name):
        result.add(name.lower())
    return result


def formula_components(definition: str, concept_name: str) -> set[str]:
    formula = re.split(r",?\s*where\b", definition, maxsplit=1, flags=re.I)[0]
    components = set(re.findall(r"\\text\{([^{}]+)\}", formula))
    components.update(re.findall(r"\b[A-Z][A-Za-z0-9_]{2,}\b", formula))
    concept_tokens = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", concept_name.lower()))
    excluded = {"abs", "log", "sqrt", "exp", "case", "when", "then", "high", "low", "medium"} | concept_tokens
    out = set()
    for component in components:
        token = re.sub(r"[^A-Za-z0-9_]", "", component)
        if len(token) > 1 and token.lower() not in excluded:
            out.add(token.lower())
    return out


def dependency_ids(parent: dict[str, Any], entries: dict[int, dict[str, Any]]) -> dict[int, str]:
    """KB entries that `parent` depends on: children_knowledge, '#N' ids, or names in its definition."""
    deps: dict[int, str] = {}
    children = parent.get("children_knowledge", -1)
    for child in children if isinstance(children, list) else [children]:
        if isinstance(child, int) and child >= 0:
            deps[child] = "children_knowledge"
    definition = str(parent.get("definition", ""))
    for match in re.finditer(r"(?:knowledge\s*)?#\s*(\d+)", definition, re.I):
        child_id = int(match.group(1))
        if child_id in entries and child_id != parent.get("id"):
            deps.setdefault(child_id, "definition_id_reference")
    lower = definition.lower()
    own = aliases(parent)
    for child_id, child in entries.items():
        if child_id == parent.get("id"):
            continue
        full = str(child.get("knowledge", "")).lower()
        matched = bool(full) and len(full) >= 8 and full in lower
        if not matched:
            # An acronym the parent itself carries is a self-reference, not a link to a namesake.
            matched = any(
                len(a) >= 3 and re.search(rf"\b{re.escape(a)}\b", lower)
                for a in aliases(child) if a != full and a not in own
            )
        if matched:
            deps.setdefault(child_id, "definition_name_reference")
    return deps


# ---------------------------------------------------------------------------
# Duplicate knowledge entries (ANF-3)
# ---------------------------------------------------------------------------

def concept_key(entry: dict[str, Any]) -> str:
    name = str(entry["knowledge"]).strip()
    acronym = re.findall(r"\(([A-Z][A-Z0-9_-]{1,})\)\s*$", name)
    return acronym[0].lower() if acronym else name.lower()


def normalized_definition(entry: dict[str, Any]) -> str:
    text = str(entry.get("definition", ""))
    text = re.split(r",?\s*(?:\\text\{\s*)?where\b|,\s*used to\b", text, maxsplit=1, flags=re.I)[0]
    text = re.sub(r"\\text\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"10\^(?:\{(\d+)\}|(\d+))", lambda m: str(10 ** int(m.group(1) or m.group(2))), text)
    text = text.replace("{,}", "").replace("$", "")
    return re.sub(r"\s+", "", text).lower()


def duplicate_groups(kb: dict[int, dict[str, Any]]) -> list[list[int]]:
    """Entries with the same concept key AND the same normalized definition."""
    buckets: dict[tuple[str, str], list[int]] = defaultdict(list)
    for entry_id, entry in kb.items():
        buckets[(concept_key(entry), normalized_definition(entry))].append(entry_id)
    return sorted(sorted(ids) for ids in buckets.values() if len(ids) > 1)


# ---------------------------------------------------------------------------
# c-Interact dialogue parsing
# ---------------------------------------------------------------------------

def numbered_fields(record: dict[str, Any], prefix: str) -> list[tuple[int, str]]:
    out = []
    for key, value in record.items():
        m = re.fullmatch(rf"{re.escape(prefix)}_(\d+)", key)
        if m and isinstance(value, str):
            out.append((int(m.group(1)), value))
    return sorted(out)


def extract_sql(text: str) -> str:
    fenced = re.search(r"```(?:postgresql|sql)?\s*(.*?)```", text, re.I | re.S)
    return fenced.group(1).strip() if fenced else text.strip()


def extract_external_knowledge(prompt: str) -> list[dict[str, Any]]:
    m = re.search(r"# External Knowledge:\s*```json\s*(.*?)\s*```\s*# Instructions:", prompt, re.S)
    return [json.loads(l) for l in m.group(1).splitlines() if l.strip()] if m else []


def clarification_answers(record: dict[str, Any]) -> list[dict[str, Any]]:
    """User-simulator answers, recovered as the delta between consecutive cumulative prompts."""
    prompts = numbered_fields(record, "prompt_turn")
    answers = []
    for (prev_turn, prev), (turn, cur) in zip(prompts, prompts[1:]):
        if cur.startswith(prev):
            delta = cur[len(prev):]
        else:
            common = 0
            for a, b in zip(prev, cur):
                if a != b:
                    break
                common += 1
            delta = cur[common:]
        m = re.search(r"(?s)^(.*?)\n-\s*User:\s*(.*?)(?=\n\n### Turn|\Z)", delta)
        if m and m.group(2).strip():
            answers.append({"after_turn": prev_turn, "next_turn": turn, "user_answer": m.group(2).strip()})
    return answers


REFUSAL = re.compile(r"^\s*Sorry, this question is out of scope", re.I)


def identifier_tokens(text: str) -> set[str]:
    return {t.lower() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text) if len(t) > 1}


def normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


# --- explicit user facts (claims) and whether a SQL honors them ---

THRESHOLD_PATTERNS = [
    (r"\b(?:more than|greater than|above|over)\s+(-?\d+(?:\.\d+)?)", ">"),
    (r"\b(?:at least|minimum(?:\s+(?:is|of))?)\s+(-?\d+(?:\.\d+)?)", ">="),
    (r"\b(?:less than|below|under)\s+(-?\d+(?:\.\d+)?)", "<"),
    (r"\b(?:at most|no more than|maximum(?:\s+(?:is|of))?)\s+(-?\d+(?:\.\d+)?)", "<="),
    (r"\b(?:exactly|equal to)\s+(-?\d+(?:\.\d+)?)", "="),
]


def rejected_context(answer: str, start: int, end: int) -> bool:
    boundary = r"\.(?=\s+[A-Z])|\n"
    prior = [m.end() for m in re.finditer(boundary, answer[:start])]
    s_start = prior[-1] if prior else 0
    nxt = re.search(boundary, answer[end:])
    s_end = end + nxt.start() if nxt else len(answer)
    sentence = answer[s_start:s_end].lower()
    return bool(re.search(
        r"not what (?:we(?:'re| are)?|the task)|not relevant|does not involve|"
        r"not the same|different,\s*stricter|rather than|instead of",
        sentence,
    ))


def extract_claims(answer: str) -> list[dict[str, Any]]:
    claims: list[dict[str, Any]] = []
    for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*(>=|<=|>|<|=)\s*(-?\d+(?:\.\d+)?)\s*(%)?", answer):
        if rejected_context(answer, m.start(), m.end()):
            continue
        value = float(m.group(3)) / (100 if m.group(4) else 1)
        claims.append({"kind": "threshold", "operator": m.group(2), "value": value, "text": m.group(0)})
    for pattern, op in THRESHOLD_PATTERNS:
        for m in re.finditer(pattern, answer, re.I):
            if rejected_context(answer, m.start(), m.end()):
                continue
            value = float(m.group(1))
            if "%" in answer[m.end(): m.end() + 2]:
                value /= 100
            claims.append({"kind": "threshold", "operator": op, "value": value, "text": m.group(0)})
    for m in re.finditer(r"`([^`\n]{1,160})`", answer):
        value = m.group(1).strip()
        preceding = answer[max(0, m.start() - 120): m.start()].lower()
        if re.search(r"(?:not|nor|does not|do not|is not|isn't|instead of|rather than).{0,100}$", preceding):
            continue
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", value):
            claims.append({"kind": "identifier", "value": value, "text": m.group(0)})
        elif ("your-sql" not in value.lower() and not re.search(r"<[^>]+>", value)
              and any(o in value for o in ("=", ">", "<", "*", "/", "+"))):
            claims.append({"kind": "formula", "value": value, "text": m.group(0)})
    seen, out = set(), []
    for c in claims:
        key = (c["kind"], normalized(str(c.get("value"))), c.get("operator"))
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def number_pattern(value: float) -> str:
    return str(int(value)) if value.is_integer() else re.escape(f"{value:g}")


def threshold_honored(sql: str, op: str, value: float) -> bool:
    if op == "=" and re.search(rf"\b{number_pattern(value)}(?:\.0+)?\b", sql):
        return True
    candidates = [(op, value)]
    if value.is_integer():
        candidates += {">": [(">=", value + 1)], ">=": [(">", value - 1)],
                       "<": [("<=", value - 1)], "<=": [("<", value + 1)]}.get(op, [])
    return any(re.search(rf"{re.escape(o)}\s*{number_pattern(v)}(?:\D|$)", sql, re.I) for o, v in candidates)


def claim_honored(claim: dict[str, Any], sql: str) -> bool:
    sql_ids = identifier_tokens(sql)
    if claim["kind"] == "threshold":
        return threshold_honored(sql, claim["operator"], claim["value"])
    if claim["kind"] == "identifier":
        required = identifier_tokens(claim["value"])
        return bool(required) and required <= sql_ids
    required_ids = identifier_tokens(claim["value"])
    required_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", claim["value"]))
    ratio = len(required_ids & sql_ids) / len(required_ids) if required_ids else 1.0
    return ratio >= 0.8 and all(n in sql for n in required_nums)


# Lexical misses that a reading of the SQL shows to be honored. Keyed by (task, claim text).
ADJUDICATED_CLAIMS = {
    ("alien_9", "below 0.5"): "The user describes the Low class as 'everything else (AOI below 0.5, ...)'; "
                              "the SQL implements it as the ELSE branch after 'WHEN aoi >= 0.5 AND aoi <= 0.8'.",
    ("archeology_5", "`2 * SQRT(error_ratio)`"): "Last written SQL computes '- 2.0 * SQRT(ep.avg_error_ratio)'.",
    ("archeology_5", "`error_ratio`"): "Last written SQL names the per-site error ratio 'avg_error_ratio', "
                                       "computed as AVG(sr.errvalmm / sp.scanresolmm).",
}


def last_written_sql(record: dict[str, Any]) -> str:
    sqls = [extract_sql(v) for _, v in numbered_fields(record, "prediction_turn")
            if re.search(r"```(?:postgresql|sql)", v, re.I)]
    return sqls[-1] if sqls else ""


def stated_constants(text: str) -> set[str]:
    text = re.sub(r"10\^(?:\{(\d+)\}|(\d+))", lambda m: str(10 ** int(m.group(1) or m.group(2))), text).replace("{,}", "")
    return {n.rstrip("0").rstrip(".") if "." in n else n for n in re.findall(r"\d+(?:\.\d+)?", text)}


def definition_content(entry: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Numeric constants and quoted literals of a definition (formula part, before 'where')."""
    definition = str(entry.get("definition", ""))
    formula = re.split(r",?\s*(?:\\text\{\s*)?where\b", definition, maxsplit=1, flags=re.I)[0]
    return stated_constants(formula), {x.lower() for x in re.findall(r"'([^']+)'", definition)}


# ---------------------------------------------------------------------------
# c-Interact
# ---------------------------------------------------------------------------

def c_interact() -> dict[str, Any]:
    base = RELEASE / C_DIR
    records = load_jsonl(base / "sql_results_debug.jsonl")
    status = {r["instance_id"]: r["status"] for r in load_jsonl(base / "sql_results_debug_output_with_status.jsonl")}
    status_main = {r["instance_id"]: r["status"] for r in load_jsonl(base / "sql_results_output_with_status.jsonl")}
    assert status == status_main, "phase-1 status differs between debug and main output"

    tasks: dict[str, Any] = {}
    for rec in records:
        tid, db = rec["instance_id"], rec["selected_database"]
        kb = load_kb(db)
        deleted = sorted({a["deleted_knowledge"] for a in rec.get("knowledge_ambiguity", [])
                          if a.get("deleted_knowledge") is not None})
        visible = {i: e for i, e in kb.items() if i not in deleted}
        prompt_kb = extract_external_knowledge(rec["prompt_turn_1"])
        assert {e["id"]: e for e in prompt_kb} == visible, f"{tid}: prompt knowledge differs from KB minus deleted"
        passed = status[tid] == "success"
        answers = clarification_answers(rec)
        substantive = [a["user_answer"] for a in answers if not REFUSAL.match(a["user_answer"])]
        said = "\n".join(substantive)

        # ANF-1: a visible entry depends on a deleted entry.
        orphans = [
            {"visible_id": p, "visible": visible[p]["knowledge"], "deleted_id": d,
             "deleted": kb[d]["knowledge"], "via": src}
            for p in sorted(visible) for d, src in dependency_ids(visible[p], kb).items() if d in deleted
        ]
        repair = {}
        for d in sorted({o["deleted_id"] for o in orphans}):
            entry = kb[d]
            named = any(re.search(rf"\b{re.escape(a)}\b", said.lower()) for a in aliases(entry))
            constants, literals = definition_content(entry)
            stated = bool(constants | literals) and constants <= stated_constants(said) and \
                all(l in said.lower() for l in literals)
            repair[d] = {"concept": entry["knowledge"], "named_by_user": named,
                         "constants_and_literals_stated_by_user": stated,
                         "constants": sorted(constants), "literals": sorted(literals)}

        # ANF-2: explicit user facts not present in the SQL.
        final = str((rec.get("pred_sqls") or [""])[-1]).strip()
        written = last_written_sql(rec)
        claim_rows = []
        for a in answers:
            for c in extract_claims(a["user_answer"]):
                claim_rows.append({
                    "after_turn": a["after_turn"], "kind": c["kind"], "text": c["text"],
                    "in_final_submission": claim_honored(c, final),
                    "in_last_written_sql": claim_honored(c, written),
                    "adjudication": ADJUDICATED_CLAIMS.get((tid, c["text"])),
                })

        # ANF-3: both members of a duplicate pair are in the prompt.
        dups = [g for g in duplicate_groups(kb) if all(i in visible for i in g)]

        tasks[tid] = {
            "database": db, "passed": passed, "deleted_ids": deleted,
            "anf1_orphan_references": orphans, "anf1_repair": repair,
            "final_submission_is_error": final == "ERROR!",
            "final_submission": final, "last_written_sql": written,
            "anf2_claims": claim_rows,
            "anf3_duplicate_groups_in_prompt": [[{"id": i, "concept": kb[i]["knowledge"]} for i in g] for g in dups],
        }

    def count(pred):
        ids = [t for t, v in tasks.items() if pred(v)]
        return {"tasks": ids, "n": len(ids), "n_fail": sum(not tasks[t]["passed"] for t in ids)}

    def anf2(field: str, adjudicated: bool):
        return count(lambda v: any(not c[field] and not (adjudicated and c["adjudication"]) for c in v["anf2_claims"]))

    def repaired(v, rule):
        if not v["anf1_repair"]:
            return False
        keys = ["named_by_user"] if rule == "names" else ["named_by_user", "constants_and_literals_stated_by_user"]
        return all(any(r[k] for k in keys) for r in v["anf1_repair"].values())

    anf1 = count(lambda v: v["anf1_orphan_references"])
    repair_rules = {}
    for rule in ("names", "names_or_states_constants"):
        rep = [t for t in anf1["tasks"] if repaired(tasks[t], rule)]
        unrep = [t for t in anf1["tasks"] if t not in rep]
        repair_rules[rule] = {
            "repaired": rep, "n_repaired": len(rep),
            "n_repaired_pass": sum(tasks[t]["passed"] for t in rep),
            "unrepaired": unrep, "n_unrepaired_pass": sum(tasks[t]["passed"] for t in unrep),
        }
    n_claims = sum(len(v["anf2_claims"]) for v in tasks.values())
    return {
        "n_tasks": len(tasks), "n_pass": sum(v["passed"] for v in tasks.values()),
        "passing_tasks": [t for t, v in tasks.items() if v["passed"]],
        "anf1": anf1,
        "anf1_repair_by_dialogue": repair_rules,
        "anf2": {
            "n_claims": n_claims,
            "final_submission_lexical": anf2("in_final_submission", False),
            "final_submission_adjudicated": anf2("in_final_submission", True),
            "last_written_sql_lexical": anf2("in_last_written_sql", False),
            "last_written_sql_adjudicated": anf2("in_last_written_sql", True),
            "tasks_with_error_final_submission": [t for t, v in tasks.items() if v["final_submission_is_error"]],
            "adjudications": {f"{t} | {c}": r for (t, c), r in ADJUDICATED_CLAIMS.items()},
        },
        "anf3": count(lambda v: v["anf3_duplicate_groups_in_prompt"]),
        "tasks": tasks,
    }


# ---------------------------------------------------------------------------
# a-Interact
# ---------------------------------------------------------------------------

SYSTEM_NOTE = re.compile(r"\n\n\[SYSTEM NOTE:.*\]\s*$", re.S)


def function_responses(result: dict[str, Any]) -> list[dict[str, Any]]:
    parts = [p for ev in result.get("adk_events", []) for p in ((ev.get("content") or {}).get("parts") or [])
             if p.get("type") == "function_response"]
    traj = result["tool_trajectory"]
    assert len(parts) == len(traj) and all(p["name"] == t["tool"] for p, t in zip(parts, traj)), \
        f"{result['instance_id']}: adk events do not align with tool_trajectory"
    return parts


def knowledge_names(result: dict[str, Any]) -> list[str] | None:
    """Full names list from adk_events (the tool_trajectory copy is truncated)."""
    for step, part in zip(result["tool_trajectory"], function_responses(result)):
        if step["tool"] == "get_all_external_knowledge_names":
            raw = json.loads(part["response"])["result"] if isinstance(part["response"], str) else part["response"]["result"]
            return json.loads(SYSTEM_NOTE.sub("", raw))
    return None


def retrievals(result: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for step in result["tool_trajectory"]:
        if step["tool"] != "get_knowledge_definition":
            continue
        try:
            parsed = json.loads(step.get("result", ""))
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(parsed, dict) and "id" in parsed:
            out.append({"requested": (step.get("args") or {}).get("knowledge_name"), "entry": parsed})
    return out


def phase1_submissions(traj: list[dict[str, Any]]) -> list[dict[str, Any]]:
    subs = []
    for step in traj:
        if step["tool"] == "submit_sql":
            subs.append(step)
            if "Moving to Phase 2" in str(step.get("result", "")):
                break
    return subs


def parametric_substitution(child: dict[str, Any], sql: str) -> bool:
    lower = sql.lower()
    tokens = set(re.findall(r"[a-z_][a-z0-9_]*", lower))
    if any(len(a) >= 3 and re.search(rf"\b{re.escape(a)}\b", lower) for a in aliases(child)):
        return True
    comps = formula_components(str(child.get("definition", "")), str(child.get("knowledge", "")))
    return len(comps) >= 2 and len(comps & tokens) / len(comps) >= 0.5


def anf1_task(result: dict[str, Any]) -> dict[str, Any]:
    kb = load_kb(result["database"])
    assert not any(s["tool"] == "get_all_knowledge_definitions" for s in result["tool_trajectory"])
    fetched = retrievals(result)
    visible_fields = ("id", "knowledge", "description", "definition")
    for f in fetched:
        kb_entry = {k: kb[int(f["entry"]["id"])][k] for k in visible_fields if k in kb[int(f["entry"]["id"])]}
        assert f["entry"] == kb_entry, f"{result['instance_id']}: fetched entry {f['entry']['id']} differs from KB"
    retrieved = {int(f["entry"]["id"]) for f in fetched}
    injected = {int(e["id"]) for e in result.get("injected_knowledge", [])}
    unresolved = [
        {"parent_id": p, "parent": kb[p]["knowledge"], "missing_id": c, "missing": kb[c]["knowledge"], "via": src}
        for p in sorted(retrieved | injected) for c, src in dependency_ids(kb[p], kb).items()
        if c not in retrieved and c not in injected
    ]
    subs = phase1_submissions(result["tool_trajectory"])
    final_sql = str((subs[-1].get("args") or {}).get("sql", "")) if subs else ""
    for u in unresolved:
        u["substituted_in_final_phase1_sql"] = parametric_substitution(kb[u["missing_id"]], final_sql)
    return {"retrieved_ids": sorted(retrieved), "injected_ids": sorted(injected),
            "unresolved_references": unresolved,
            "substitution": any(u["substituted_in_final_phase1_sql"] for u in unresolved)}


def strip_sql_comments(sql: str) -> str:
    return re.sub(r"/\*.*?\*/", " ", re.sub(r"--[^\n]*", " ", sql), flags=re.S)


def sql_statements(sql: str) -> list[str]:
    body = re.sub(r"\$\$.*?\$\$", "$$", strip_sql_comments(sql), flags=re.S)
    return [s.strip() for s in body.split(";") if s.strip()]


def set_columns(statement: str) -> list[str]:
    m = re.search(r"\bSET\b", statement, re.I)
    if not m:
        return []
    depth, quote, cols, start, i = 0, False, [], m.end(), m.end()
    text = statement
    while i < len(text):
        ch = text[i]
        if ch == "'":
            quote = not quote
        elif not quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif depth == 0 and ch == ",":
                cols.append(text[start:i])
                start = i + 1
            elif depth == 0 and re.match(r"\s(?:FROM|WHERE|RETURNING)\b", text[i:], re.I):
                break
        i += 1
    cols.append(text[start:i])
    return [m2.group(1).lower() for c in cols if (m2 := re.match(r"\s*\"?(\w+)\"?\s*=", c))]


def mutation_analysis(result: dict[str, Any]) -> dict[str, Any]:
    """Does the accepted phase-1 SQL overwrite or delete stored values, and is any old value kept?"""
    subs = phase1_submissions(result["tool_trajectory"])
    accepted = subs[-1]["args"]["sql"] if result["phase1_passed"] else ""
    added: set[tuple[str, str]] = set()
    overwrites = []
    for st in sql_statements(accepted):
        m = re.match(r"ALTER\s+TABLE\s+\"?(\w+)\"?\s+ADD\s+(?:COLUMN\s+)?\"?(\w+)", st, re.I)
        if m:
            added.add((m.group(1).lower(), m.group(2).lower()))
        m = re.match(r"UPDATE\s+\"?(\w+)\"?", st, re.I)
        if m:
            table = m.group(1).lower()
            cols = [c for c in set_columns(st) if (table, c) not in added]
            if cols:
                overwrites.append({"statement": "UPDATE", "table": table, "columns": cols})
        m = re.match(r"(DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?|DROP\s+TABLE)\s+\"?(\w+)", st, re.I)
        if m:
            overwrites.append({"statement": m.group(1).split()[0].upper(), "table": m.group(2).lower()})
    keeps_old = any(re.search(r"\bRETURNING\b|\bINSERT\s+INTO\b|\bCREATE\s+TABLE\b.*\bAS\b|\bSELECT\b[^;]*\bINTO\b",
                              strip_sql_comments(s["args"].get("sql", "")), re.I | re.S) for s in subs)
    return {"accepted_phase1_sql": accepted, "overwrites": overwrites, "keeps_old_values": keeps_old}


def a_interact() -> dict[str, Any]:
    base = RELEASE / "a-interact"
    results = []
    for name in ("smoke.json", "batch19.json"):
        results += json.loads((base / "baseline" / name).read_text(encoding="utf-8"))["results"]
    tasks: dict[str, Any] = {}
    for r in results:
        tid, kb = r["instance_id"], load_kb(r["database"])
        names = knowledge_names(r)
        name_to_id = {e["knowledge"]: i for i, e in kb.items()}   # the environment keys the KB by name
        groups = duplicate_groups(kb)
        listed_twice = [g for g in groups if names and sum(kb[i]["knowledge"] in names for i in g) >= 2
                        and len({kb[i]["knowledge"] for i in g}) == len(g)]
        shadowed = [g for g in groups if len({kb[i]["knowledge"] for i in g}) < len(g)]
        fetch_counts = Counter(int(f["entry"]["id"]) for f in retrievals(r))
        fetched_twice = sorted(i for i, n in fetch_counts.items() if n > 1)
        tasks[tid] = {
            "database": r["database"], "phase1_passed": bool(r["phase1_passed"]),
            "phase2_passed": bool(r["phase2_passed"]),
            "anf1": anf1_task(r),
            "anf2": mutation_analysis(r),
            "anf3": {
                "names_list_length": len(names) if names is not None else None,
                "duplicate_pair_listed_under_two_names": [[{"id": i, "concept": kb[i]["knowledge"]} for i in g]
                                                          for g in listed_twice],
                "same_entry_fetched_twice": [{"id": i, "concept": kb[i]["knowledge"], "times": fetch_counts[i]}
                                             for i in fetched_twice],
                "duplicate_pair_hidden_by_name_collision": [
                    {"ids": g, "concept": kb[g[0]]["knowledge"], "exposed_id": name_to_id[kb[g[0]]["knowledge"]]}
                    for g in shadowed],
            },
        }

    def count(pred, fail_key="phase1_passed"):
        ids = [t for t, v in tasks.items() if pred(v)]
        return {"tasks": ids, "n": len(ids), "n_fail": sum(not tasks[t][fail_key] for t in ids)}

    anf1 = count(lambda v: v["anf1"]["unresolved_references"])
    candidates = [t for t in anf1["tasks"] if not tasks[t]["phase1_passed"] and tasks[t]["anf1"]["substitution"]]

    interventions = {}
    injected_sets = json.loads((base / "intervention/interventions.json").read_text(encoding="utf-8"))
    for name in ("results.json", "results_direct.json"):
        data = json.loads((base / "intervention" / name).read_text(encoding="utf-8"))
        per = {}
        for r in data["results"]:
            a = anf1_task(r)
            kb = load_kb(r["database"])
            # References left open by the injected entries themselves.
            injected_open = sorted({c for i in a["injected_ids"] for c in dependency_ids(kb[i], kb)
                                    if c not in a["injected_ids"] and c not in a["retrieved_ids"]})
            per[r["instance_id"]] = {
                "injected_ids": a["injected_ids"], "phase1_passed": bool(r["phase1_passed"]),
                "n_unresolved": len(a["unresolved_references"]),
                "unresolved_references": a["unresolved_references"],
                "references_left_open_by_injected_entries": injected_open,
            }
        interventions[name] = {
            "n_tasks": len(per),
            "n_cleared": sum(v["n_unresolved"] == 0 for v in per.values()),
            "n_phase1_passed": sum(v["phase1_passed"] for v in per.values()),
            "tasks": per,
        }
    assert {k: sorted(e["id"] for e in v) for k, v in injected_sets.items()} == \
        {k: v["injected_ids"] for k, v in interventions["results.json"]["tasks"].items()}

    return {
        "n_tasks": len(tasks),
        "n_phase1_pass": sum(v["phase1_passed"] for v in tasks.values()),
        "n_phase2_pass": sum(v["phase2_passed"] for v in tasks.values()),
        "anf1": {**anf1, "intervention_candidates": candidates},
        "anf2": count(lambda v: v["anf2"]["overwrites"] and not v["anf2"]["keeps_old_values"], "phase2_passed"),
        "anf3_listed_under_two_names": count(lambda v: v["anf3"]["duplicate_pair_listed_under_two_names"]),
        "anf3_fetched_twice": count(lambda v: v["anf3"]["same_entry_fetched_twice"]),
        "anf3": count(lambda v: v["anf3"]["duplicate_pair_listed_under_two_names"]
                      or v["anf3"]["same_entry_fetched_twice"]),
        "interventions": interventions,
        "tasks": tasks,
    }


def kb_duplicates() -> dict[str, Any]:
    out = {}
    for path in sorted(KB_ROOT.glob("*/*_kb.jsonl")):
        db = path.parent.name
        out[db] = [[{"id": i, "concept": load_kb(db)[i]["knowledge"]} for i in g] for g in duplicate_groups(load_kb(db))]
    return {db: g for db, g in out.items() if g}


def pct(n: int, d: int) -> str:
    return f"{n}/{d} ({round(100 * n / d)}%)"


def main() -> None:
    global KB_ROOT
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kb-root", type=Path, default=KB_ROOT,
                        help="folder with <db>/<db>_kb.jsonl (default: kb/ in this release)")
    parser.add_argument("--output", type=Path, default=RELEASE / "audit/evidence/bird_interact.json")
    args = parser.parse_args()
    KB_ROOT = args.kb_root

    c, a = c_interact(), a_interact()
    out = {"kb_duplicate_groups": kb_duplicates(), "c_interact": c, "a_interact": a}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    n_c, n_a = c["n_tasks"], a["n_tasks"]
    c2, rep = c["anf2"], c["anf1_repair_by_dialogue"]
    iv = a["interventions"]
    lines = [
        "BIRD-Interact-lite",
        f"  c-Interact pass: {c['n_pass']}/{n_c} {c['passing_tasks']}",
        f"  a-Interact pass: phase 1 {a['n_phase1_pass']}/{n_a}, phase 2 {a['n_phase2_pass']}/{n_a}",
        "",
        "Table cells",
        f"  ANF-1 c-Interact: {pct(c['anf1']['n'], n_c)} see an entry referencing a removed entry; "
        f"{c['anf1']['n_fail']} of these {c['anf1']['n']} fail",
        f"  ANF-1 a-Interact: {pct(a['anf1']['n'], n_a)} use a definition referencing an unfetched one; "
        f"{a['anf1']['n_fail']} of these {a['anf1']['n']} fail",
        f"  ANF-2 c-Interact: final submission misses a user-stated fact: "
        f"{pct(c2['final_submission_adjudicated']['n'], n_c)}, {c2['final_submission_adjudicated']['n_fail']} fail "
        f"{c2['final_submission_adjudicated']['tasks']} (lexical only: {c2['final_submission_lexical']['n']}); "
        f"final submission is ERROR! in {c2['tasks_with_error_final_submission']}",
        f"           against the last SQL the agent wrote: {pct(c2['last_written_sql_adjudicated']['n'], n_c)} "
        f"{c2['last_written_sql_adjudicated']['tasks']} (lexical only: {c2['last_written_sql_lexical']['n']} "
        f"{c2['last_written_sql_lexical']['tasks']})",
        f"  ANF-2 a-Interact: {pct(a['anf2']['n'], n_a)} overwrite or delete stored values in accepted phase-1 SQL "
        f"without keeping old values; {a['anf2']['n_fail']} of these {a['anf2']['n']} fail phase 2 {a['anf2']['tasks']}",
        f"  ANF-3 c-Interact: {pct(c['anf3']['n'], n_c)} see one definition listed twice; "
        f"{c['anf3']['n_fail']} of these {c['anf3']['n']} fail",
        f"  ANF-3 a-Interact: {pct(a['anf3']['n'], n_a)} see one definition twice; {a['anf3']['n_fail']} of these "
        f"{a['anf3']['n']} fail (listed under two names: {a['anf3_listed_under_two_names']['tasks']}; "
        f"fetched twice: {a['anf3_fetched_twice']['tasks']})",
        "",
        "Repair discussion",
        f"  a-Interact closure injection: {iv['results.json']['n_cleared']}/{iv['results.json']['n_tasks']} cleared, "
        f"{iv['results.json']['n_phase1_passed']} pass phase 1 (candidates {a['anf1']['intervention_candidates']})",
        f"  a-Interact direct injection:  {iv['results_direct.json']['n_cleared']}/{iv['results_direct.json']['n_tasks']} "
        f"cleared, {iv['results_direct.json']['n_phase1_passed']} pass phase 1",
    ]
    for rule, r in rep.items():
        lines.append(f"  c-Interact repaired in dialogue ({rule}): {r['n_repaired']}/{c['anf1']['n']}, "
                     f"{r['n_repaired_pass']} of these pass; unrepaired {r['unrepaired']} pass: {r['n_unrepaired_pass']}")
    shown = args.output.resolve()
    lines.append(f"\nEvidence: {shown.relative_to(RELEASE) if RELEASE in shown.parents else shown}")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
