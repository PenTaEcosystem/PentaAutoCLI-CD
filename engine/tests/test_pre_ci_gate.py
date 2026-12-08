import shutil
from pathlib import Path

import pytest

try:
    from engine.hooks.pre_ci_gate import GateStatus, PreCIGateRunner
except ImportError:
    from hooks.pre_ci_gate import GateStatus, PreCIGateRunner


WORKSPACE_ROOT = Path(__file__).resolve().parents[2]


def _gate_by_id(report, gate_id: str):
    return next(gate for gate in report.gates if gate.gate_id == gate_id)


def test_biome_v2_blocks_ai_antipatterns(tmp_path):
    bad_ts = tmp_path / "ai_generated.ts"
    bad_ts.write_text(
        'export async function ping(): Promise<string> { return "ok"; }\n'
        "export function run(input: any): void {\n"
        "  const unused = 123;\n"
        '  console.log("debug", input);\n'
        '  eval("1 + 1");\n'
        "  ping();\n"
        '  throw new Error("TODO: finish");\n'
        "}\n",
        encoding="utf-8",
    )

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    report = runner.run(tmp_path, stack="typescript")
    gate_1 = _gate_by_id(report, "gate_1")

    assert report.overall_status == "FAIL"
    assert gate_1.status == GateStatus.FAIL
    assert len(gate_1.diagnostics) >= 4
    prompt = report.failed_diagnostics_prompt
    assert "noExplicitAny" in prompt
    assert "noFloatingPromises" in prompt
    # the production config copied in for type-aware rules is removed after the run
    assert not (tmp_path / "biome.json").exists()
    assert "Production AI Gate" in prompt


def test_biome_v2_passes_clean_typescript(tmp_path):
    clean_ts = tmp_path / "clean_module.ts"
    clean_ts.write_text(
        "export interface Order {\n"
        "  id: string;\n"
        "  amount: number;\n"
        "}\n\n"
        "export async function calculateTotal(order: Order): Promise<number> {\n"
        "  return order.amount * 2;\n"
        "}\n\n"
        "export async function execute(order: Order): Promise<number> {\n"
        "  return await calculateTotal(order);\n"
        "}\n",
        encoding="utf-8",
        newline="\n",
    )

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    report = runner.run(tmp_path, stack="typescript")
    gate_1 = _gate_by_id(report, "gate_1")

    assert gate_1.status == GateStatus.PASS
    assert report.overall_status == "PASS"


def test_gate0_blocks_hardcoded_secret_bad_sql_and_ast_eval(tmp_path):
    fake_aws = "AKIA" + "IOSFODNN7EXAMPLE"
    bad_py = tmp_path / "leaky_worker.py"
    bad_py.write_text(
        f'SECRET = "{fake_aws}"\n'
        'BAD_SQL = "SELECT FROM WHERE GROUP BY"\n'
        "def run_unsafe():\n"
        '    return eval("1 + 1")\n',
        encoding="utf-8",
    )

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    report = runner.run(tmp_path, stack="python")
    gate_0 = _gate_by_id(report, "gate_0")
    rules = {diag.rule for diag in gate_0.diagnostics}

    assert report.overall_status == "FAIL"
    assert gate_0.status == GateStatus.FAIL
    assert "secret/aws-access-key" in rules
    assert "sqlglot/invalid-sql" in rules
    assert "ast-grep/python-no-eval-exec" in rules


def test_gate2_python_ruff_and_pytest_pass_and_fail(tmp_path):
    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)

    good_dir = tmp_path / "good_mod"
    good_dir.mkdir()
    (good_dir / "service.py").write_text(
        "def add_numbers(a: int, b: int) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
    )
    (good_dir / "test_service.py").write_text(
        "from service import add_numbers\n\n\n"
        "def test_add_numbers():\n"
        "    assert add_numbers(2, 3) == 5\n",
        encoding="utf-8",
    )

    good_report = runner.run(good_dir, stack="python")
    assert good_report.overall_status == "PASS"
    assert _gate_by_id(good_report, "gate_2").status == GateStatus.PASS

    bad_dir = tmp_path / "bad_mod"
    bad_dir.mkdir()
    (bad_dir / "service.py").write_text(
        "import os\n\n"
        "def add_numbers(a: int, b: int) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
    )
    (bad_dir / "test_service.py").write_text(
        "from service import add_numbers\n\n\n"
        "def test_failing():\n"
        "    assert add_numbers(2, 2) == 5\n",
        encoding="utf-8",
    )

    bad_report = runner.run(bad_dir, stack="python")
    bad_gate_2 = _gate_by_id(bad_report, "gate_2")
    bad_rules = {diag.rule for diag in bad_gate_2.diagnostics}

    assert bad_report.overall_status == "FAIL"
    assert bad_gate_2.status == GateStatus.FAIL
    assert "ruff/F401" in bad_rules
    assert "pytest/test-failure" in bad_rules


def test_gate2_rust_real_cargo_test_offline(tmp_path):
    if not shutil.which("cargo"):
        pytest.skip("cargo not installed")

    crate_dir = tmp_path / "rust_mod"
    src_dir = crate_dir / "src"
    src_dir.mkdir(parents=True)
    (crate_dir / "Cargo.toml").write_text(
        '[package]\nname = "rust_mod"\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (src_dir / "lib.rs").write_text(
        "pub fn double(v: i32) -> i32 { v * 2 }\n\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    use super::double;\n\n"
        "    #[test]\n"
        "    fn it_doubles() {\n"
        "        assert_eq!(double(21), 42);\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    report = runner.run(crate_dir, stack="rust")
    gate_2 = _gate_by_id(report, "gate_2")

    assert gate_2.status == GateStatus.PASS
    assert report.overall_status == "PASS"


def test_gate2_php_missing_tool_never_fakes_pass(tmp_path, monkeypatch):
    php_dir = tmp_path / "laravel_mod"
    php_dir.mkdir()
    (php_dir / "OrderService.php").write_text(
        "<?php\nclass OrderService {}\n",
        encoding="utf-8",
    )

    orig_which = shutil.which

    def fake_which(cmd: str):
        if cmd == "php":
            return None
        return orig_which(cmd)

    monkeypatch.setattr(shutil, "which", fake_which)

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    report_non_strict = runner.run(php_dir, stack="laravel", strict_tools=False)
    gate_2 = _gate_by_id(report_non_strict, "gate_2")
    assert gate_2.status == GateStatus.SKIPPED_TOOL_MISSING
    assert gate_2.status != GateStatus.PASS

    report_strict = runner.run(php_dir, stack="laravel", strict_tools=True)
    assert report_strict.overall_status == "FAIL"


def test_missing_python_policy_tools_never_fake_pass(tmp_path, monkeypatch):
    # eval() here is caught only by ast-grep + ruff S307; hiding both must not yield PASS.
    mod_dir = tmp_path / "eval_only"
    mod_dir.mkdir()
    (mod_dir / "worker.py").write_text("def run(expr):\n    return eval(expr)\n", encoding="utf-8")

    orig_which = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda cmd: None if cmd in {"ruff", "ast-grep", "sg"} else orig_which(cmd)
    )

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    report = runner.run(mod_dir)
    assert _gate_by_id(report, "gate_0").status == GateStatus.SKIPPED_TOOL_MISSING
    assert _gate_by_id(report, "gate_2").status == GateStatus.SKIPPED_TOOL_MISSING
    assert report.overall_status == "FAIL"

    lenient = runner.run(mod_dir, strict_tools=False)
    assert lenient.overall_status == "PASS"  # opt-out still works for local debugging


def test_gate0_sql_with_quoted_values_is_not_false_positive(tmp_path):
    # Real Claude Haiku output: a regex cut this literal at the first inner quote and flagged valid SQL.
    (tmp_path / "repo.py").write_text(
        'SCHEMA = """\n'
        "CREATE TABLE t (\n"
        "    id TEXT PRIMARY KEY,\n"
        "    status TEXT NOT NULL CHECK (status IN ('active', 'inactive'))\n"
        ')\n"""\n'
        "BROKEN = \"SELECT FROM WHERE\"\n"
        "def find(conn, tid):\n"
        "    return conn.execute(f\"SELECT * FROM t WHERE id = {tid}\")\n",
        encoding="utf-8",
    )
    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    rules = [(d.rule, d.line) for d in _gate_by_id(runner.run(tmp_path), "gate_0").diagnostics if d.rule.startswith("sqlglot")]
    assert ("sqlglot/invalid-sql", 7) in rules  # the genuinely broken one
    assert ("sqlglot/fstring-sql", 9) in rules  # injection-prone f-string SQL
    assert not any(line == 1 for _, line in rules)  # CHECK (status IN ('a','b')) is valid


def test_toolchain_feedback_keeps_errors_not_progress_noise():
    from engine.hooks.pre_ci_gate import DiagnosticItem, GateCheckResult, _signal_lines
    noisy = "\n".join([f"   Compiling dep{i} v1.0" for i in range(30)]
                      + ["src/services.rs:8:29: error[E0015]: cannot call non-const fn", "error: could not compile"])
    kept = _signal_lines(noisy)
    assert "Compiling" not in kept and "error[E0015]" in kept
    gate = GateCheckResult(gate_id="gate_2", name="g", status=GateStatus.FAIL, duration_ms=0, tool_used="cargo",
                           summary="", diagnostics=[DiagnosticItem(file="Cargo.toml", rule="cargo/check", message="line one\n" + kept)])
    prompt = PreCIGateRunner._build_diagnostics_prompt([gate])
    assert "error[E0015]" in prompt  # used to be cut after 220 flattened chars


def test_gate0_ignores_english_docstrings_starting_with_sql_verbs(tmp_path):
    mod = tmp_path / "zeikin"
    mod.mkdir()
    (mod / "models.py").write_text(
        '"""Select helpers for tax modeling."""\n\n\n'
        "class TaxRate:\n"
        '    """Update or choose tax rate categories."""\n\n'
        "    @classmethod\n"
        "    def from_food(cls, flag: bool) -> Decimal | str:\n"
        '        """Select the applicable tax rate category from the food flag."""\n'
        '        return "KEIGEN" if flag else "HYOJUN"\n',
        encoding="utf-8",
    )
    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    gate_0 = _gate_by_id(runner.run(tmp_path, stack="python"), "gate_0")
    sql_diags = [d for d in gate_0.diagnostics if d.rule.startswith("sqlglot")]
    assert sql_diags == []
    assert gate_0.status == GateStatus.PASS


def test_non_ast_grep_sg_binary_on_linux_does_not_masquerade_as_ast_grep(tmp_path, monkeypatch):
    import engine.hooks.pre_ci_gate as gate_mod

    mod_dir = tmp_path / "py_mod"
    mod_dir.mkdir()
    (mod_dir / "ok.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")

    orig_which = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd: None if cmd == "ast-grep" else ("/usr/bin/sg" if cmd == "sg" else orig_which(cmd)),
    )
    orig_run = gate_mod._run_subprocess
    monkeypatch.setattr(
        gate_mod,
        "_run_subprocess",
        lambda cmd, **kw: (1, "", "Usage: sg [options]") if cmd[0] == "/usr/bin/sg" else orig_run(cmd, **kw),
    )

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    report = runner.run(mod_dir, stack="python")
    gate_0 = _gate_by_id(report, "gate_0")
    assert gate_0.status == GateStatus.SKIPPED_TOOL_MISSING
    assert report.overall_status == "FAIL"
    assert "tool-missing" in report.failed_diagnostics_prompt


def test_gate2_typescript_runs_tsc_and_node_unit_tests(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node not installed")
    mod = tmp_path / "calc"
    mod.mkdir()
    (mod / "package.json").write_text('{"type": "module"}\n', encoding="utf-8")
    (mod / "tsconfig.json").write_text(
        '{\n  "compilerOptions": {\n    "target": "ES2022",\n    "module": "NodeNext",\n'
        '    "moduleResolution": "NodeNext",\n    "strict": true,\n    "noEmit": true,\n'
        '    "allowImportingTsExtensions": true,\n    "verbatimModuleSyntax": true\n  },\n'
        '  "include": ["./**/*.ts"]\n}\n',
        encoding="utf-8",
    )
    (mod / "service.ts").write_text(
        "export function double(n: number): number {\n  return n * 2;\n}\n",
        encoding="utf-8",
    )
    (mod / "service.test.ts").write_text(
        'import assert from "node:assert/strict";\n'
        'import { it } from "node:test";\n'
        'import { double } from "./service.ts";\n\n'
        'it("doubles", () => {\n  assert.equal(double(21), 42);\n});\n',
        encoding="utf-8",
    )

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    good = runner.run(tmp_path, stack="typescript", auto_fix=True)
    g2 = _gate_by_id(good, "gate_2")
    assert good.overall_status == "PASS", good.failed_diagnostics_prompt
    assert g2.status == GateStatus.PASS
    assert "tsc" in g2.tool_used and "node-test" in g2.tool_used

    # Break unit test assertion: Gate 2 must catch it via node --test.
    (mod / "service.ts").write_text(
        "export function double(n: number): number {\n  return n * 3;\n}\n",
        encoding="utf-8",
    )
    bad = runner.run(tmp_path, stack="typescript", auto_fix=True)
    g2_bad = _gate_by_id(bad, "gate_2")
    assert bad.overall_status == "FAIL"
    assert g2_bad.status == GateStatus.FAIL
    assert any(d.rule == "node-test/test-failure" for d in g2_bad.diagnostics)


def test_gate0_blocks_unsolicited_markdown_and_unavailable_stubs(tmp_path):
    mod = tmp_path / "markdown_mod"
    mod.mkdir()
    (mod / "service.ts").write_text(
        'export const RENDERER_BLOCKED = "markdown renderer unavailable: markdown-it is not installed";\n'
        "export function render(): string {\n"
        '  throw new Error("renderer unavailable");\n'
        "}\n",
        encoding="utf-8",
    )
    (mod / "NOTES.md").write_text("# Unsolicited agent notes\n", encoding="utf-8")

    runner = PreCIGateRunner(workspace_root=WORKSPACE_ROOT)
    report = runner.run(tmp_path, stack="typescript")
    gate_0 = _gate_by_id(report, "gate_0")
    rules = {d.rule for d in gate_0.diagnostics}

    assert report.overall_status == "FAIL"
    assert gate_0.status == GateStatus.FAIL
    assert "policy/unsolicited-markdown" in rules
    assert "policy/unimplemented-stub" in rules
    assert "policy/unavailable-stub-constant" in rules

    # Removing the unsolicited .md and implementing real behavior passes Gate 0.
    (mod / "NOTES.md").unlink()
    (mod / "service.ts").write_text(
        "// Never throw unavailable stubs in production.\n"
        "export function render(text: string): string {\n"
        "  return `<p>${text}</p>`;\n"
        "}\n",
        encoding="utf-8",
    )
    clean_report = runner.run(tmp_path, stack="typescript")
    assert _gate_by_id(clean_report, "gate_0").status == GateStatus.PASS
