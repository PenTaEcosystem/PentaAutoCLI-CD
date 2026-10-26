"""
Hook Runner
Coordinates local verification hooks (Syntax AST, SQLGlot validation, Pytest)
Returns structured feedback for the Gemini CLI feedback loop.
"""

from pathlib import Path
from typing import Dict, Any, List

try:
    from engine.hooks.validate_syntax import validate_module_syntax
    from engine.hooks.validate_sql import validate_module_sql
    from engine.hooks.run_tests import run_module_tests
except ImportError:
    from hooks.validate_syntax import validate_module_syntax
    from hooks.validate_sql import validate_module_sql
    from hooks.run_tests import run_module_tests


class HookRunner:
    def __init__(self, target_base_dir: Path):
        self.target_base_dir = target_base_dir

    def run_ast_check(self) -> bool:
        """Run AST syntax check on all Python files under target_base_dir."""
        res = validate_module_syntax(self.target_base_dir)
        return res.get("status") == "PASS"

    def run_sqlglot_check(self) -> bool:
        """Run SQLGlot validation on all SQL literals under target_base_dir."""
        res = validate_module_sql(self.target_base_dir)
        return res.get("status") == "PASS"

    def run_all(self, module_name: str) -> Dict[str, Any]:
        mod_dir = self.target_base_dir / module_name
        tests_dir = mod_dir / "tests"

        # 1. Syntax check
        syntax_res = validate_module_syntax(mod_dir)
        if syntax_res.get("status") == "FAIL":
            return {
                "passed": False,
                "stage": "syntax_validation",
                "feedback": "Syntax errors detected:\n" + "\n".join(syntax_res.get("errors", [])),
            }

        # 2. SQL check
        sql_res = validate_module_sql(mod_dir)
        if sql_res.get("status") == "FAIL":
            return {
                "passed": False,
                "stage": "sql_validation",
                "feedback": "SQL queries failed SQLGlot validation:\n" + "\n".join(sql_res.get("errors", [])),
            }

        # 3. Unit test execution
        test_res = run_module_tests(tests_dir)
        if test_res.get("status") == "FAIL":
            return {
                "passed": False,
                "stage": "unit_tests",
                "feedback": "Pytest failed:\n" + test_res.get("stdout", ""),
            }

        return {
            "passed": True,
            "stage": "complete",
            "feedback": "All local hooks passed (Syntax AST, SQLGlot, Pytest)!",
        }


if __name__ == "__main__":
    import sys
    mod = sys.argv[1] if len(sys.argv) > 1 else "auth"
    runner = HookRunner(Path("target_codebase"))
    res = runner.run_all(mod)
    print(res["feedback"])
    if not res["passed"]:
        sys.exit(1)
    sys.exit(0)
