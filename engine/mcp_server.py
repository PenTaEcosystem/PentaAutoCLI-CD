"""
MCP server: lets an engineer review and edit module specs by chatting (Claude Code / Claude Desktop).

  claude mcp add penta-spec -- python <repo>/engine/mcp_server.py

Every edit goes into <module>.spec.json (the single source of truth) and re-renders the brief, exactly like
the dashboard and `cli.py answer`. There is deliberately NO approve tool: an AI agent running with relaxed
permissions could otherwise sign off its own spec. Approval stays a human action (/board or `cli.py approve`).
"""

import re
import sys
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE))

from mcp.server.fastmcp import FastMCP

from engine.spec_generator.board import build_board
from engine.spec_generator.spec_store import (
    answer,
    example_problem,
    load_spec,
    save_spec,
    spec_json_path,
    write_brief,
)

mcp = FastMCP("penta-spec")


def _modules_dir(project: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", project or ""):
        raise ValueError("project must be a plain name (letters, digits, _ or -)")
    path = WORKSPACE / "specs" / project / "modules"
    if not path.is_dir():
        raise ValueError(f"unknown project '{project}'")
    return path


def _load(project: str, module: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", module or ""):
        raise ValueError("module must be a plain name")
    spec = load_spec(spec_json_path(_modules_dir(project), module))
    if spec is None:
        raise ValueError(f"no spec for module '{module}' in project '{project}'")
    return spec


def _save(project: str, spec: dict[str, Any]) -> None:
    modules_dir = _modules_dir(project)
    write_brief(modules_dir, spec["module"], spec)
    save_spec(spec_json_path(modules_dir, spec["module"]), spec)


@mcp.tool()
def list_modules(project: str) -> list[dict[str, Any]]:
    """Modules of a migration project with their Kanban column, task progress and open questions."""
    board = build_board(_modules_dir(project).parent)
    return [
        {k: card.get(k) for k in ("module", "column", "state", "deps", "blocked_by", "tasks_done", "tasks_manual")}
        | {"tasks_total": len(card.get("tasks", [])), "open_questions": len(card.get("open_questions", []))}
        for card in board["modules"]
    ]


@mcp.tool()
def get_spec(project: str, module: str) -> dict[str, Any]:
    """The full spec JSON of one module: facts, interface, rules with examples, questions/answers, plan, approval."""
    return _load(project, module)


@mcp.tool()
def answer_question(project: str, module: str, number: int, text: str) -> str:
    """Record the engineer's decision for open question `number` (1-based). Decisions bind the coding agent."""
    answer(_modules_dir(project), module, number, text)
    return f"Saved decision #{number} for {module}. If the spec was approved, it now needs approval again."


@mcp.tool()
def upsert_rule(
    project: str, module: str, text: str, rule_id: str = "", source: str = "",
    examples: list[dict[str, Any]] | None = None,
) -> str:
    """Add a business rule, or update rule `rule_id`. Examples: {"entry", "input", "expected": {"value"}|{"error"}}."""
    spec = _load(project, module)
    examples = examples or []
    problems = [p for p in (example_problem(e, spec.get("interface", [])) for e in examples) if p]
    rule = next((r for r in spec["rules"] if r["id"] == rule_id), None) if rule_id else None
    if rule_id and rule is None:
        raise ValueError(f"no rule '{rule_id}' in {module}")
    if rule is None:
        rule = {"id": f"R{len(spec['rules']) + 1}", "text": text, "source": source, "examples": examples, "origin": "engineer"}
        spec["rules"].append(rule)
    else:
        rule.update(text=text, origin="engineer", **({"source": source} if source else {}), **({"examples": examples} if examples else {}))
    _save(project, spec)
    warning = f" Warning, not executable as acceptance tests: {problems}" if problems else ""
    return f"Saved rule {rule['id']} in {module}. Approval is required again before it is built.{warning}"


@mcp.tool()
def set_plan_notes(project: str, module: str, notes: str) -> str:
    """Free-text plan notes for the coding agent (architecture constraints, naming, libraries to use)."""
    spec = _load(project, module)
    spec.setdefault("plan", {})["notes"] = notes
    _save(project, spec)
    return f"Saved plan notes for {module}. Approval is required again before it is built."


if __name__ == "__main__":
    mcp.run()
