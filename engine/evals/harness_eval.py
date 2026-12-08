"""
Quantitative Harness Evaluation (`pstack` / `continual-learning` style).

Aggregates real migration telemetry from `specs/<project>/cli_sessions_<stack>/cli_*.json`,
`modules/*.spec.json`, `contracts.json`, and `board.py` so every change to prompts, gates,
extractors, or model tiers is measured objectively instead of guessed.

CLI usage:
    python -m engine.evals.harness_eval specs/chatwoot --stack typescript
    python -m engine.evals.harness_eval specs/chatwoot --stack typescript --json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

try:
    from engine.spec_generator.board import build_board
    from engine.spec_generator.spec_store import (
        acceptance_cases,
        load_contracts,
        load_spec,
        spec_json_path,
        uncovered_interfaces,
    )
except ImportError:
    from spec_generator.board import build_board
    from spec_generator.spec_store import (
        acceptance_cases,
        load_contracts,
        load_spec,
        spec_json_path,
        uncovered_interfaces,
    )

STACK_SESSION_DIR = {
    "typescript": "cli_sessions_ts",
    "laravel": "cli_sessions_laravel",
    "rust": "cli_sessions_rust",
    "golang": "cli_sessions_go",
    "fastapi": "cli_sessions_fastapi",
    "python": "cli_sessions",
    "refactor": "cli_sessions_refactor",
}


def _session_dir(project_dir: Path, stack: str) -> Path:
    preferred = project_dir / STACK_SESSION_DIR.get(stack, f"cli_sessions_{stack}")
    if preferred.is_dir():
        return preferred
    fallback = project_dir / "cli_sessions"
    return fallback if fallback.is_dir() else preferred


def _parse_acceptance_counts(summary: str | None) -> tuple[int, int]:
    """Parse '15 passed, 0 failed' -> (15, 0)."""
    if not summary or "passed" not in summary:
        return 0, 0
    passed = failed = 0
    for part in summary.split(","):
        tokens = part.strip().split()
        if len(tokens) >= 2 and tokens[0].isdigit():
            if tokens[1].startswith("passed"):
                passed = int(tokens[0])
            elif tokens[1].startswith("failed"):
                failed = int(tokens[0])
    return passed, failed


def evaluate_project(project_dir: Path, stack: str = "typescript") -> dict[str, Any]:
    """Compute quantitative harness metrics for one migrated project + target stack."""
    project_dir = project_dir.resolve()
    sessions_dir = _session_dir(project_dir, stack)
    modules_dir = project_dir / "modules"

    session_files = sorted(sessions_dir.glob("cli_*.json")) if sessions_dir.is_dir() else []
    contracts = load_contracts(project_dir)
    contracts_count = sum(len(v) for v in contracts.values())

    per_module: list[dict[str, Any]] = []
    gate_blocks: Counter[str] = Counter()
    by_model: dict[str, dict[str, Any]] = {}

    merged = 0
    attempt_1_pass = 0
    self_healed = 0
    retry_escalations = 0
    total_acc_passed = 0
    total_acc_failed = 0
    legacy_test_paired = 0
    brief_bytes_total = 0
    legacy_md_bytes_total = 0
    brief_measured = 0
    contract_built_modules = 0

    for sf in session_files:
        try:
            sess = json.loads(sf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        mod = sess.get("module") or sf.stem.removeprefix("cli_")
        status = sess.get("status", "UNKNOWN")
        build = sess.get("build") or {}
        attempts = build.get("attempts") or []
        model_label = sess.get("model") or build.get("agent") or "unknown"

        spec = load_spec(spec_json_path(modules_dir, mod)) if modules_dir.is_dir() else None
        legacy_tests = (spec or {}).get("legacy_tests") or []
        if legacy_tests:
            legacy_test_paired += 1
        spec_cases_count = len(acceptance_cases(spec)) if spec else 0
        uncovered = uncovered_interfaces(spec) if spec else []

        acc_p, acc_f = _parse_acceptance_counts(build.get("acceptance"))
        total_acc_passed += acc_p
        total_acc_failed += acc_f

        used_retry = any(a.get("model_tier") == "retry" for a in attempts)
        if used_retry:
            retry_escalations += 1

        for att in attempts:
            report = att.get("gate_report") or {}
            for gate in report.get("gates") or []:
                if gate.get("status") == "FAIL":
                    for diag in gate.get("diagnostics") or []:
                        rule = diag.get("rule") or f"{gate.get('gate_id', 'gate')}/fail"
                        gate_blocks[rule] += 1

        if status == "MERGED":
            merged += 1
            if len(attempts) == 1:
                attempt_1_pass += 1
            elif len(attempts) >= 2:
                self_healed += 1

        mod_contracts = sess.get("contracts") or {}
        if mod_contracts:
            contract_built_modules += 1

        brief_stats = (sess.get("context_stats") or {}).get("brief_stats") or build.get("brief_stats") or {}
        if brief_stats.get("brief_bytes") and brief_stats.get("legacy_md_bytes"):
            brief_measured += 1
            brief_bytes_total += int(brief_stats["brief_bytes"])
            legacy_md_bytes_total += int(brief_stats["legacy_md_bytes"])

        m_bucket = by_model.setdefault(
            model_label,
            {"modules": 0, "merged": 0, "attempt_1_pass": 0, "self_healed": 0, "acceptance_passed": 0},
        )
        m_bucket["modules"] += 1
        if status == "MERGED":
            m_bucket["merged"] += 1
            if len(attempts) == 1:
                m_bucket["attempt_1_pass"] += 1
            elif len(attempts) >= 2:
                m_bucket["self_healed"] += 1
        m_bucket["acceptance_passed"] += acc_p

        per_module.append({
            "module": mod,
            "status": status,
            "model": model_label,
            "attempts": len(attempts),
            "retry_escalated": used_retry,
            "acceptance_passed": acc_p,
            "acceptance_failed": acc_f,
            "spec_cases": spec_cases_count,
            "uncovered_interfaces": uncovered,
            "legacy_tests_paired": len(legacy_tests),
            "contracts": sorted(mod_contracts.keys()),
            "brief_saved_pct": brief_stats.get("saved_pct"),
        })

    total = len(per_module)
    for bucket in by_model.values():
        n = bucket["modules"]
        bucket["attempt_1_pass_rate_pct"] = round(bucket["attempt_1_pass"] / n * 100, 1) if n else 0.0
        bucket["merge_rate_pct"] = round(bucket["merged"] / n * 100, 1) if n else 0.0

    board_summary: dict[str, Any] = {}
    if (project_dir / "graph.json").exists():
        b = build_board(project_dir)
        board_summary = {
            "total_graph_modules": len(b.get("modules", [])),
            "done_on_board": sum(1 for m in b.get("modules", []) if m.get("column") == "done"),
            "cycle_groups": len(b.get("cycle_groups", [])),
            "cyclic_modules": sum(len(g) for g in b.get("cycle_groups", [])),
        }

    saved_pct = (
        round((1 - brief_bytes_total / legacy_md_bytes_total) * 100, 1)
        if legacy_md_bytes_total > 0
        else 0.0
    )

    return {
        "project": project_dir.name,
        "stack": stack,
        "summary": {
            "total_sessions": total,
            "merged": merged,
            "merge_rate_pct": round(merged / total * 100, 1) if total else 0.0,
            "attempt_1_pass": attempt_1_pass,
            "attempt_1_pass_rate_pct": round(attempt_1_pass / total * 100, 1) if total else 0.0,
            "self_healed": self_healed,
            "retry_escalations": retry_escalations,
            "acceptance_passed": total_acc_passed,
            "acceptance_failed": total_acc_failed,
            "legacy_tests_paired_modules": legacy_test_paired,
            "contracts_active": contracts_count,
            "contract_built_modules": contract_built_modules,
            "brief_compression": {
                "measured_modules": brief_measured,
                "brief_bytes_total": brief_bytes_total,
                "legacy_md_bytes_total": legacy_md_bytes_total,
                "saved_pct": saved_pct,
            },
        },
        "board": board_summary,
        "by_model": by_model,
        "gate_blocks_by_rule": dict(gate_blocks.most_common()),
        "modules": per_module,
    }


def format_report_text(report: dict[str, Any]) -> str:
    """Human-readable terminal table for harness eval output."""
    s = report["summary"]
    b = report.get("board") or {}
    lines = [
        f"=== HARNESS EVAL: {report['project']} [{report['stack']}] ===",
        (
            f"Merged: {s['merged']}/{s['total_sessions']} ({s['merge_rate_pct']}%) | "
            f"Attempt-1 Pass: {s['attempt_1_pass']}/{s['total_sessions']} ({s['attempt_1_pass_rate_pct']}%) | "
            f"Self-Healed: {s['self_healed']} | Retry Escalations: {s['retry_escalations']}"
        ),
        (
            f"Acceptance: {s['acceptance_passed']} passed, {s['acceptance_failed']} failed | "
            f"Legacy-Test Paired Specs: {s['legacy_tests_paired_modules']} | "
            f"Active Contracts: {s['contracts_active']} (Contract-built modules: {s['contract_built_modules']})"
        ),
    ]
    bc = s["brief_compression"]
    if bc["measured_modules"]:
        lines.append(
            f"Slim Brief JSON ({bc['measured_modules']} mod): {bc['brief_bytes_total']}B vs "
            f"{bc['legacy_md_bytes_total']}B MD ({bc['saved_pct']}% saved)"
        )
    if b:
        lines.append(
            f"Board: {b.get('done_on_board', 0)}/{b.get('total_graph_modules', 0)} done | "
            f"SCCs: {b.get('cycle_groups', 0)} ({b.get('cyclic_modules', 0)} cyclic modules)"
        )
    if report["by_model"]:
        lines.append("\nBy Model:")
        for model, stats in sorted(report["by_model"].items()):
            lines.append(
                f"  - {model}: merged {stats['merged']}/{stats['modules']} ({stats['merge_rate_pct']}%), "
                f"attempt-1 {stats['attempt_1_pass']}/{stats['modules']} ({stats['attempt_1_pass_rate_pct']}%), "
                f"acceptance {stats['acceptance_passed']} passed"
            )
    if report["gate_blocks_by_rule"]:
        lines.append("\nGate Blocks Caught Across Attempts (continual-learning ledger):")
        for rule, cnt in report["gate_blocks_by_rule"].items():
            lines.append(f"  - {rule}: {cnt}")
    lines.append("\nModules:")
    for m in report["modules"]:
        ctag = f" [contract:{','.join(m['contracts'])}]" if m["contracts"] else ""
        ltag = f" [legacy_tests:{m['legacy_tests_paired']}]" if m["legacy_tests_paired"] else ""
        lines.append(
            f"  - {m['module']:<36} {m['status']:<8} att={m['attempts']} "
            f"acc={m['acceptance_passed']}/{m['acceptance_passed'] + m['acceptance_failed']} "
            f"model={m['model']}{ltag}{ctag}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate penta-autocli-v2 migration harness metrics.")
    parser.add_argument("project_dir", help="Path to specs/<project> directory")
    parser.add_argument("--stack", default="typescript", help="Target stack (default: typescript)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    args = parser.parse_args(argv)

    project_path = Path(args.project_dir)
    if not project_path.is_dir():
        print(f"Project spec directory not found: {project_path}", file=sys.stderr)
        return 1
    report = evaluate_project(project_path, stack=args.stack)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
