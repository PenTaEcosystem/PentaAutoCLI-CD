"""
Kanban board = a read-only view derived from what the pipeline already records. Nothing here is stored,
so the board can never disagree with the specs and builds, and moving a card by hand cannot fake progress.

  spec  -> plan -> tasks:  one task per interface function, per business rule, per dependency
  tasks -> done:           a rule is done only when all of its spec acceptance cases passed on the build
                           made from the currently approved spec; rules without executable examples
                           stay "manual" (a human must check them)
  module -> column:        from review state, latest build, running marker and dependencies
"""

import json
from pathlib import Path
from typing import Any

try:
    from engine.core.module_splitter import bounded_context_summary, build_order
except ImportError:
    from core.module_splitter import bounded_context_summary, build_order

from .spec_store import (
    APPROVED,
    CHANGED_AFTER_APPROVAL,
    acceptance_cases,
    brief_sha256,
    load_contracts,
    load_spec,
    normalize,
    review_state,
    spec_json_path,
)

COLUMNS = [
    ("backlog", "Backlog (chưa lập spec)"),
    ("draft", "Spec nháp / chờ duyệt"),
    ("blocked", "Bị chặn (phụ thuộc / vòng DAG)"),
    ("approved", "Đã duyệt, chờ build"),
    ("running", "AI đang làm"),
    ("needs_review", "Cần người xem"),
    ("done", "Xong"),
]
FAILED_BUILDS = {"NEEDS_HUMAN_REVIEW", "AGENT_MISSING", "MISSING_CONTEXT"}


def running_path(project_dir: Path) -> Path:
    return project_dir / "running.json"


def latest_session(project_dir: Path, module: str) -> dict[str, Any] | None:
    sessions = sorted(project_dir.glob(f"cli_sessions*/cli_{module}.json"), key=lambda p: p.stat().st_mtime)
    for path in reversed(sessions):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            continue
    return None


def _status(results: list[str]) -> str:
    if not results:
        return "manual"
    if all(r == "passed" for r in results):
        return "done"
    return "failed" if "failed" in results else "todo"


def derive_tasks(spec: dict[str, Any], case_results: dict[str, str], dep_columns: dict[str, str]) -> list[dict[str, Any]]:
    cases = acceptance_cases(spec)
    tasks: list[dict[str, Any]] = []
    for fn in spec.get("interface", []):
        ids = [c["id"] for c in cases if c["entry"] == fn["name"]]
        results = [case_results[i] for i in ids if i in case_results]
        status = "manual" if not ids else "done" if "passed" in results else "failed" if "failed" in results else "todo"
        tasks.append({"id": f"IF:{fn['name']}", "kind": "interface", "status": status,
                      "title": f"{fn['name']}({', '.join(fn.get('params', []))})", "cases": ids})
    for rule in spec.get("rules", []):
        ids = [c["id"] for c in cases if c["id"].split("#")[0] == rule["id"]]
        status = _status([case_results.get(i, "todo") for i in ids]) if ids else "manual"
        tasks.append({"id": rule["id"], "kind": "rule", "status": status, "title": rule.get("text", ""), "cases": ids})
    for dep, column in sorted(dep_columns.items()):
        tasks.append({"id": f"DEP:{dep}", "kind": "dependency", "status": "done" if column == "done" else "todo",
                      "title": f"Dùng lại module {dep}", "cases": []})
    return tasks


def build_board(project_dir: Path) -> dict[str, Any]:
    modules_dir = project_dir / "modules"
    graph_file = project_dir / "graph.json"
    try:
        graph = json.loads(graph_file.read_text(encoding="utf-8")) if graph_file.exists() else {"modules": {}}
    except (OSError, ValueError):
        graph = {"modules": {}}
    names = sorted(set(graph.get("modules", {})) | {p.name[: -len(".spec.json")] for p in modules_dir.glob("*.spec.json")})
    deps = {m: set(graph.get("modules", {}).get(m, {}).get("dependencies", [])) & set(names) for m in names}
    contracts = load_contracts(project_dir)
    running = {}
    if running_path(project_dir).exists():
        try:
            running = json.loads(running_path(project_dir).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            running = {}

    bc = bounded_context_summary(names, {m: ds - contracts.get(m, set()) for m, ds in deps.items()})
    columns: dict[str, str] = {}
    cards = []
    for mod in build_order(names, deps):  # dependencies first: their column decides "blocked"
        spec = load_spec(spec_json_path(modules_dir, mod))
        state = review_state(modules_dir, mod) if spec else "MISSING"
        session = latest_session(project_dir, mod)
        current = brief_sha256(modules_dir, mod)
        fresh = bool(session and current and session.get("spec_sha256") == current)  # built from this approved spec
        cycle_peers = bc["cycle_peers"].get(mod, [])
        under_contract = {d for d in contracts.get(mod, set()) if review_state(modules_dir, d) == APPROVED}
        blocked_by = sorted(d for d in deps[mod] if d not in under_contract and columns.get(d) != "done")
        if running.get("module") == mod:
            column = "running"
        elif spec is None:
            column = "backlog"
        elif state != APPROVED:
            column = "draft"
        elif fresh and session.get("status") == "BLOCKED_CYCLE":
            column = "blocked"
        elif fresh and session.get("status") == "MERGED":
            column = "done"
        elif fresh and session.get("status") in FAILED_BUILDS:
            column = "needs_review"
        elif cycle_peers or blocked_by:
            column = "blocked"
        else:
            column = "approved"
        columns[mod] = column
        if spec is None:
            cards.append({
                "module": mod,
                "column": column,
                "files": len(graph["modules"].get(mod, {}).get("files", [])),
                "dag_clean": not cycle_peers,
                "cycle_peers": cycle_peers,
            })
            continue
        build = (session or {}).get("build") or {}
        questions = normalize(spec)["questions"]
        case_results = build.get("acceptance_cases", {}) if fresh else {}
        if column == "done" and not case_results:
            # A merge requires every spec acceptance case to pass, so a fresh merged build passed them all
            # (builds made before per-case results were recorded have only the summary).
            case_results = {c["id"]: "passed" for c in acceptance_cases(spec)}
        tasks = derive_tasks(spec, case_results, {d: columns.get(d, "backlog") for d in deps[mod]})
        cards.append({
            "module": mod,
            "column": column,
            "state": state,
            "changed_after_approval": state == CHANGED_AFTER_APPROVAL,
            "stack": spec.get("plan", {}).get("stack"),
            "files": len(spec.get("facts", {}).get("files", [])),
            "deps": sorted(deps[mod]),
            "blocked_by": blocked_by,
            "dag_clean": not cycle_peers,
            "cycle_peers": cycle_peers,
            "approval": spec.get("approval"),
            "extraction_error": spec.get("extraction_error"),
            "rules_extracted": bool(spec.get("rules_extracted")),
            "open_questions": [{"n": i, "question": q["question"]} for i, q in enumerate(questions, 1) if not (q.get("answer") or "").strip()],
            "decisions": [{"n": i, "question": q["question"], "answer": q["answer"]} for i, q in enumerate(questions, 1) if (q.get("answer") or "").strip()],
            "tasks": tasks,
            "tasks_done": sum(t["status"] == "done" for t in tasks),
            "tasks_manual": sum(t["status"] == "manual" for t in tasks),
            "last_build": {
                k: build.get(k) for k in ("status", "summary", "agent", "acceptance", "worktree", "revert_command")
            } | {"fresh": fresh, "attempts": len(build.get("attempts", []))} if session else None,
        })
    return {"project": project_dir.name, "columns": [{"key": k, "label": label} for k, label in COLUMNS],
            "modules": cards, "running": running or None,
            "dag_clean": bc["dag_clean"], "cycle_groups": bc["cycle_groups"]}
