import json
from pathlib import Path

from engine.hooks.pre_ci_gate import PreCIGateRunner
from engine.pipeline.app_shell_generator import generate_typescript_app_shell

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]


def test_app_shell_generator_creates_runnable_gate_clean_shell(tmp_path: Path):
    proj = tmp_path / "demo"
    out = proj / "output" / "demo_ts"
    (proj / "modules").mkdir(parents=True)
    (proj / "cli_sessions_ts").mkdir(parents=True)
    (out / "mod_calc").mkdir(parents=True)

    graph = {
        "modules": {"mod_calc": {"files": ["calc.js"], "dependencies": []}},
        "database": {
            "tables": {
                "accounts": {
                    "name": "accounts",
                    "columns": [
                        {"name": "id", "type": "BIGINT", "pk": True},
                        {"name": "name", "type": "STRING"},
                        {"name": "active", "type": "BOOLEAN"},
                    ],
                },
                "messages": {
                    "name": "messages",
                    "columns": [
                        {"name": "id", "type": "BIGINT", "pk": True},
                        {"name": "account_id", "type": "BIGINT"},
                        {"name": "content", "type": "TEXT"},
                    ],
                },
            }
        },
    }
    (proj / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    (out / "mod_calc" / "tsconfig.json").write_text(
        json.dumps({"compilerOptions": {"noEmit": True}, "include": ["./**/*.ts"]}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (out / "mod_calc" / "service.ts").write_text(
        "export function double(n: number): number {\n  return n * 2;\n}\n",
        encoding="utf-8",
        newline="\n",
    )

    info = generate_typescript_app_shell(proj, out, stack="typescript")
    assert info["ddl_tables"] == 2
    assert info["merged_modules"] == 1
    assert "app_shell/server.ts" in info["files"]

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    report = runner.run(out / "app_shell", stack="typescript", auto_fix=True)
    assert report.overall_status == "PASS", report.failed_diagnostics_prompt
