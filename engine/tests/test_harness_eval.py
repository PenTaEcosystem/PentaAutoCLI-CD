"""Tests for the quantitative harness evaluation module (engine.evals.harness_eval)."""

import json
from pathlib import Path

from engine.evals.harness_eval import evaluate_project, format_report_text


def test_evaluate_project_aggregates_models_gate_blocks_and_contracts(tmp_path: Path):
    proj = tmp_path / "demo"
    (proj / "cli_sessions_ts").mkdir(parents=True)
    (proj / "modules").mkdir(parents=True)

    (proj / "contracts.json").write_text(
        json.dumps({"contracts": [{"consumer": "mod_b", "provider": "mod_p", "by": "eng", "at": "2026-11-24"}]}),
        encoding="utf-8",
    )
    (proj / "modules" / "mod_a.spec.json").write_text(
        json.dumps({
            "module": "mod_a",
            "interface": [{"name": "fn_a", "params": ["x"]}],
            "rules": [{"id": "R1", "text": "ok", "examples": [{"entry": "fn_a", "input": {"x": 1}, "expected": {"value": 2}}]}],
            "legacy_tests": ["specs/mod_a.spec.js"],
        }),
        encoding="utf-8",
    )
    (proj / "cli_sessions_ts" / "cli_mod_a.json").write_text(
        json.dumps({
            "module": "mod_a",
            "status": "MERGED",
            "model": "Claude Code (opus, high)",
            "context_stats": {"brief_stats": {"brief_bytes": 800, "legacy_md_bytes": 1000, "saved_pct": 20.0}},
            "build": {
                "agent": "claude",
                "acceptance": "10 passed, 0 failed",
                "attempts": [{"attempt": 1, "model_tier": "primary", "gate": "PASS"}],
            },
        }),
        encoding="utf-8",
    )
    (proj / "cli_sessions_ts" / "cli_mod_b.json").write_text(
        json.dumps({
            "module": "mod_b",
            "status": "MERGED",
            "model": "Claude Code (haiku)",
            "contracts": {"mod_p": "abc123"},
            "build": {
                "agent": "claude",
                "acceptance": "5 passed, 0 failed",
                "attempts": [
                    {
                        "attempt": 1,
                        "model_tier": "primary",
                        "gate": "FAIL",
                        "gate_report": {
                            "gates": [{
                                "gate_id": "gate_0",
                                "status": "FAIL",
                                "diagnostics": [{"rule": "policy/unsolicited-markdown"}],
                            }]
                        },
                    },
                    {"attempt": 2, "model_tier": "retry", "gate": "PASS"},
                ],
            },
        }),
        encoding="utf-8",
    )

    rep = evaluate_project(proj, stack="typescript")
    s = rep["summary"]
    assert s["total_sessions"] == 2
    assert s["merged"] == 2
    assert s["attempt_1_pass"] == 1
    assert s["attempt_1_pass_rate_pct"] == 50.0
    assert s["self_healed"] == 1
    assert s["retry_escalations"] == 1
    assert s["acceptance_passed"] == 15
    assert s["legacy_tests_paired_modules"] == 1
    assert s["contracts_active"] == 1
    assert s["contract_built_modules"] == 1
    assert s["brief_compression"]["saved_pct"] == 20.0
    assert rep["gate_blocks_by_rule"] == {"policy/unsolicited-markdown": 1}
    assert rep["by_model"]["Claude Code (opus, high)"]["attempt_1_pass_rate_pct"] == 100.0
    assert rep["by_model"]["Claude Code (haiku)"]["attempt_1_pass_rate_pct"] == 0.0

    text = format_report_text(rep)
    assert "HARNESS EVAL: demo [typescript]" in text
    assert "policy/unsolicited-markdown: 1" in text
    assert "[contract:mod_p]" in text
