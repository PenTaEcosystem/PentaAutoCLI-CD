"""
Module spec store: structured JSON is the single source of truth, the Markdown brief is rendered from it.

  specs/<project>/modules/<module>.spec.json   facts, rules, questions, plan, approval
  specs/<project>/modules/spec_<module>.md     the brief the coding agent reads

Lifecycle: DRAFT --approve (a human, via CLI or dashboard)--> APPROVED, which pins the sha256 of the brief.
Stage 3 only refreshes `facts`; rules/questions/answers/plan/approval written by engineers are never
overwritten. Engineers edit the JSON (or `cli.py answer`, the dashboard): the .md is always re-rendered from it,
so the agent's brief and the acceptance tests can never disagree. Any change after approval changes the
brief's hash, so the module is treated as not approved until someone approves it again.
"""

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    from engine.hooks.acceptance import PYTHON_STACKS, entry_contract
except ImportError:
    from hooks.acceptance import PYTHON_STACKS, entry_contract

CUSTOM_MARKER = "<!-- USER_CUSTOMIZED_SPEC: true -->"

APPROVED = "APPROVED"
DRAFT = "DRAFT"
CHANGED_AFTER_APPROVAL = "CHANGED_AFTER_APPROVAL"
MISSING = "MISSING"


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text atomically with fsync so crashes/power loss never leave zero-filled files on disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def spec_json_path(modules_dir: Path, module: str) -> Path:
    return modules_dir / f"{module}.spec.json"


def spec_md_path(modules_dir: Path, module: str) -> Path:
    return modules_dir / f"spec_{module}.md"


def build_facts(graph: dict[str, Any], module: str) -> dict[str, Any]:
    """Facts machines can read from the scan (0 token): never written by the AI."""
    mod = graph.get("modules", {}).get(module, {})
    tables = sorted(mod.get("tables_accessed", []))
    db_tables = graph.get("database", {}).get("tables", {})
    return {
        "files": list(mod.get("files", [])),
        "functions": [f["name"] if isinstance(f, dict) else str(f) for f in mod.get("functions", [])],
        "tables": tables,
        "table_columns": {t: db_tables[t].get("columns", []) for t in tables if t in db_tables},
        "dependencies": sorted(mod.get("dependencies", [])),
        "dead_code_candidates": list(mod.get("dead_code_candidates", [])),
    }


def load_spec(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    raw = path.read_bytes()
    if not raw or raw.count(0) == len(raw):
        # Null-filled file left by an interrupted OS write: quarantine so callers regenerate cleanly.
        corrupt = path.with_name(f"{path.name}.corrupt")
        try:
            os.replace(path, corrupt)
        except OSError:
            pass
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def normalize(spec: dict[str, Any]) -> dict[str, Any]:
    """Questions are {"question", "answer"} objects; older specs and AI output give plain strings."""
    spec["questions"] = [
        q if isinstance(q, dict) else {"question": str(q), "answer": None} for q in spec.get("questions", [])
    ]
    return spec


def open_questions(spec: dict[str, Any]) -> list[str]:
    return [q["question"] for q in normalize(spec)["questions"] if not (q.get("answer") or "").strip()]


def save_spec(path: Path, spec: dict[str, Any]) -> None:
    normalize(spec)
    spec["updated_at"] = datetime.now(UTC).isoformat()
    _atomic_write_text(path, json.dumps(spec, ensure_ascii=False, indent=2))


def refresh_spec(modules_dir: Path, module: str, facts: dict[str, Any], stack: str) -> dict[str, Any]:
    """Create the spec, or update only its facts. Engineer-owned fields are kept as they are."""
    spec = load_spec(spec_json_path(modules_dir, module))
    if spec is None:
        spec = {
            "module": module,
            "facts": facts,
            "interface": [],
            "rules": [],
            "questions": [],
            # A module that touches no table is pure computation: don't make the agent invent a database.
            "plan": {"stack": stack, "persistence": "database" if facts["tables"] else "none"},
            "rules_extracted": False,
            "approval": None,
        }
    else:
        spec["facts"] = facts
        # The run's target stack wins: it changes the acceptance contract, so a new stack means a new approval.
        spec.setdefault("plan", {})["stack"] = stack
    return spec


def example_problem(example: dict[str, Any], interface: list[dict[str, Any]]) -> str | None:
    """Why an example cannot run as an acceptance test, or None when it can."""
    params = {i["name"]: set(i.get("params", [])) for i in interface}
    entry, inp, exp = example.get("entry"), example.get("input"), example.get("expected")
    if entry not in params:
        return f"entry `{entry}` is not in the interface"
    if not isinstance(inp, dict) or not set(inp) <= params[entry]:
        return f"input keys must be params of `{entry}`"
    if not isinstance(exp, dict) or ("value" in exp) == ("error" in exp):
        return 'expected must be {"value": ...} or {"error": "..."}'
    return None


def acceptance_cases(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Executable examples, numbered per rule (R1#1, R1#2, ...)."""
    cases = []
    for rule in spec.get("rules", []):
        for n, ex in enumerate(rule.get("examples", []), 1):
            if example_problem(ex, spec.get("interface", [])) is None:
                cases.append({"id": f"{rule['id']}#{n}", "entry": ex["entry"], "input": ex["input"], "expected": ex["expected"]})
    return cases


def uncovered_interfaces(spec: dict[str, Any]) -> list[str]:
    """Interface entries with zero valid executable acceptance examples (stub-leak risk)."""
    covered = {c["entry"] for c in acceptance_cases(spec)}
    return [i["name"] for i in spec.get("interface", []) if i.get("name") and i["name"] not in covered]


def render_markdown(spec: dict[str, Any]) -> str:
    """Deterministic: no timestamps or approval data, so re-rendering unchanged content keeps the hash."""
    f, plan = spec["facts"], spec.get("plan", {})
    out: list[str] = [
        (f"<!-- GENERATED from {spec['module']}.spec.json. Do not edit this file: edit the JSON, or use "
         "`cli.py answer` / the dashboard. Hand edits here are backed up and replaced. -->"),
        f"# Spec: module `{spec['module']}`",
        "",
        f"- Target stack: `{plan.get('stack', '?')}`",
        f"- Persistence: `{plan.get('persistence', '?')}`"
        + (" (pure computation: do NOT add a database or repository)" if plan.get("persistence") == "none" else ""),
    ]
    if plan.get("notes"):
        out.append(f"- Plan notes: {plan['notes']}")
    out += ["", "## Facts from the legacy scan", "", "Source files:"]
    out += [f"- `{p}`" for p in f["files"]] or ["- (none)"]
    out += ["", "Functions: " + (", ".join(f"`{n}`" for n in f["functions"]) or "(none)")]
    if f["tables"]:
        out += ["", "Tables:"]
        for t in f["tables"]:
            cols = f["table_columns"].get(t)
            out.append(f"- `{t}`" + (f": {', '.join(map(str, cols))}" if cols else ""))
    if f["dependencies"]:
        out += ["", "Depends on modules: " + ", ".join(f"`{d}`" for d in f["dependencies"])]

    interface = spec.get("interface", [])
    out += ["", "## Public interface (binding: acceptance tests call exactly these)", ""]
    if not interface:
        out.append("- (none defined: add one before approval, or no acceptance tests can run)")
    python_like = plan.get("stack", "python") in PYTHON_STACKS
    for i in interface:
        legacy = f"  _(legacy: `{i['legacy']}`)_" if i.get("legacy") else ""
        call = f"`{i['name']}({', '.join(i.get('params', []))})`"
        out.append(f"- `from {spec['module']} import {i['name']}` → {call}{legacy}" if python_like else f"- {call}{legacy}")
    if interface and python_like:  # wording kept byte-identical: changing it would revoke approved Python specs
        out.append("- Return the plain value (number, str, bool, list, dict), not a wrapper object; raise an "
                   "exception whose message contains the error text on failure. Non-integer numbers arrive as "
                   "`decimal.Decimal`.")
    elif interface:
        out.append("- " + entry_contract(plan.get("stack", ""), spec["module"]))

    out += ["", "## Business rules (must all be preserved)", ""]
    if not spec.get("rules"):
        out.append("- (no rules extracted yet: an engineer must add them before approval)")
    for r in spec.get("rules", []):
        mark = (
            "  (added by engineer)" if r.get("origin") == "engineer"
            else "" if r.get("source_verified", True) else "  ⚠ source not verified"
        )
        out.append(f"- **{r['id']}**: {r['text']}  _(source: `{r.get('source', '?')}`{mark})_")
        for ex in r.get("examples", []):
            problem = example_problem(ex, interface)
            call = f"{ex.get('entry', '?')}(**{json.dumps(ex.get('input'), ensure_ascii=False)})"
            out.append(
                f"  - example: `{call}` → `{json.dumps(ex.get('expected'), ensure_ascii=False)}`"
                + (f"  ⚠ not executable: {problem}" if problem else "")
            )
    questions = normalize(spec)["questions"]
    decided = [q for q in questions if (q.get("answer") or "").strip()]
    pending = [q for q in questions if not (q.get("answer") or "").strip()]
    if decided:
        out += ["", "## Engineer decisions (binding: they override the legacy code where they differ)", ""]
        out += [f"- Q: {q['question']}\n  - **A: {q['answer'].strip()}**" for q in decided]
    if pending:
        out += ["", "## Open questions (not decided yet)", ""]
        out += [f"- {q['question']}" for q in pending]
    return "\n".join(out) + "\n"


def render_agent_brief_json(spec: dict[str, Any], max_examples_per_rule: int = 1) -> str:
    """Compact machine-readable brief for Stage 4 coding agents.

    Drops source file/function lists already present in slice_<mod>.xml and Markdown prose headers,
    and caps in-prompt examples to `max_examples_per_rule` representative samples per rule (100% of
    Golden Acceptance cases still run externally outside the worktree), slashing prompt bloat by
    ~50-75% on test-heavy modules without weakening verification.
    """
    f = spec.get("facts") or {}
    plan = dict(spec.get("plan") or {})
    stack = plan.get("stack", "python")
    interface = spec.get("interface") or []

    payload: dict[str, Any] = {
        "module": spec["module"],
        "plan": plan,
        "interface": interface,
    }
    if interface:
        payload["acceptance_contract"] = entry_contract(stack, spec["module"])
    if f.get("tables"):
        payload["tables"] = {t: f.get("table_columns", {}).get(t, []) for t in f["tables"]}
    if f.get("dependencies"):
        payload["dependencies"] = f["dependencies"]

    rules_out = []
    total_examples = 0
    for r in spec.get("rules") or []:
        entry: dict[str, Any] = {"id": r["id"], "text": r["text"], "source": r.get("source", "?")}
        valid_examples = [ex for ex in r.get("examples", []) if example_problem(ex, interface) is None]
        total_examples += len(valid_examples)
        if valid_examples:
            sample = valid_examples[:max_examples_per_rule] if max_examples_per_rule > 0 else valid_examples
            entry["examples"] = sample
            if len(valid_examples) > len(sample):
                entry["total_examples"] = len(valid_examples)
        rules_out.append(entry)
    payload["rules"] = rules_out
    if total_examples:
        payload["acceptance_suite_cases"] = total_examples

    decisions = [
        q["answer"].strip()
        for q in normalize(spec)["questions"]
        if (q.get("answer") or "").strip()
    ]
    if decisions:
        payload["decisions"] = decisions
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"


def write_brief(modules_dir: Path, module: str, spec: dict[str, Any]) -> Path | None:
    """Always render the brief from the JSON, the single source of truth. Callers save `spec` afterwards.

    The brief used to win when hand-edited, so the coding agent (reading the .md) and the acceptance tests
    (built from the JSON) could disagree. A hand-edited brief is now backed up before being replaced;
    the backup path is returned so the caller can tell the engineer to move those edits into the JSON.
    """
    md = spec_md_path(modules_dir, module)
    backup = None
    if md.exists():
        current = md.read_bytes()
        is_null_corrupt = bool(current) and current.count(0) == len(current)
        last_rendered = spec.get("brief_rendered_sha256")
        if not is_null_corrupt and (
            CUSTOM_MARKER.encode() in current or (last_rendered and hashlib.sha256(current).hexdigest() != last_rendered)
        ):
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            backup = md.with_name(f"{md.name}.hand-edited-{stamp}.bak")
            backup.write_bytes(current)
    _atomic_write_text(md, render_markdown(spec))
    spec["brief_rendered_sha256"] = hashlib.sha256(md.read_bytes()).hexdigest()
    return backup


def brief_sha256(modules_dir: Path, module: str) -> str | None:
    md = spec_md_path(modules_dir, module)
    return hashlib.sha256(md.read_bytes()).hexdigest() if md.exists() else None


def review_state(modules_dir: Path, module: str) -> str:
    spec = load_spec(spec_json_path(modules_dir, module))
    current = brief_sha256(modules_dir, module)
    if spec is None or current is None:
        return MISSING
    approval = spec.get("approval") or {}
    if not approval:
        return DRAFT
    return APPROVED if approval.get("brief_sha256") == current else CHANGED_AFTER_APPROVAL


def approve(modules_dir: Path, module: str, approved_by: str, force: bool = False) -> dict[str, Any]:
    """Human sign-off. Re-renders from the JSON first, then pins exactly the brief the agent will receive.

    Refuses while questions are unanswered, unless `force` (recorded in the approval).
    """
    path = spec_json_path(modules_dir, module)
    spec = load_spec(path)
    if spec is None:
        raise FileNotFoundError(f"No spec for module '{module}' in {modules_dir}")
    pending = open_questions(spec)
    if pending and not force:
        raise ValueError(f"{module}: {len(pending)} open question(s) must be answered first (or force)")
    write_brief(modules_dir, module, spec)
    spec["approval"] = {
        "by": approved_by,
        "at": datetime.now(UTC).isoformat(),
        "brief_sha256": brief_sha256(modules_dir, module),
        "open_questions_at_approval": len(pending),
    }
    save_spec(path, spec)
    return spec


def answer(modules_dir: Path, module: str, number: int, text: str) -> dict[str, Any]:
    """Record the engineer's decision for question `number` (1-based) and re-render the brief."""
    path = spec_json_path(modules_dir, module)
    spec = load_spec(path)
    if spec is None:
        raise FileNotFoundError(f"No spec for module '{module}' in {modules_dir}")
    questions = normalize(spec)["questions"]
    if not 1 <= number <= len(questions):
        raise IndexError(f"{module} has {len(questions)} question(s); got #{number}")
    questions[number - 1]["answer"] = text.strip()
    write_brief(modules_dir, module, spec)
    save_spec(path, spec)
    return spec


# Contracts: engineer-approved cuts of real dependency cycles. "consumer -> provider under contract" means the
# consumer may be built before the provider, coding against the provider's approved spec (interface, rules,
# examples) behind a port; it is rebuilt against the real provider once that one is merged.
#   specs/<project>/contracts.json  {"contracts": [{"consumer", "provider", "by", "at"}]}
def contracts_path(project_root: Path) -> Path:
    return project_root / "contracts.json"


def load_contracts(project_root: Path) -> dict[str, set[str]]:
    """consumer -> providers it may use under contract."""
    path = contracts_path(project_root)
    out: dict[str, set[str]] = {}
    if path.exists():
        try:
            entries = json.loads(path.read_text(encoding="utf-8")).get("contracts", [])
        except (OSError, ValueError):
            entries = []
        for c in entries:
            out.setdefault(c["consumer"], set()).add(c["provider"])
    return out


def add_contracts(project_root: Path, pairs: list[tuple[str, str]], by: str) -> int:
    """Record consumer -> provider cuts (idempotent). Returns how many were new."""
    path = contracts_path(project_root)
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"contracts": []}
    have = {(c["consumer"], c["provider"]) for c in data["contracts"]}
    new = [(c, p) for c, p in dict.fromkeys(pairs) if (c, p) not in have and c != p]
    now = datetime.now(UTC).isoformat()
    data["contracts"] += [{"consumer": c, "provider": p, "by": by, "at": now} for c, p in new]
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))
    return len(new)


def contract_text(modules_dir: Path, provider: str) -> str:
    """What a consumer codes against: the provider's approved interface, rules and examples."""
    spec = load_spec(spec_json_path(modules_dir, provider)) or {}
    lines = [f"Contract of `{provider}` (approved spec; code against it, do not re-implement it):"]
    lines += [f"  - {i['name']}({', '.join(i.get('params', []))})" for i in spec.get("interface", [])]
    for rule in spec.get("rules", []):
        lines.append(f"  - {rule.get('id', '')}: {rule.get('text', '')}")
        lines += [f"      e.g. {ex.get('entry')}({ex.get('input')}) -> {ex.get('expected')}" for ex in rule.get("examples", [])]
    return "\n".join(lines)
