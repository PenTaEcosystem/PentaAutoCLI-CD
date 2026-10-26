"""
Hook: Validate Python AST Syntax
Verifies that generated files are 100% syntactically valid Python.
"""

from pathlib import Path
import ast
from typing import Dict, List


def validate_module_syntax(module_dir: Path) -> Dict[str, List[str]]:
    errors = []
    if not module_dir.exists():
        return {"errors": [f"Module directory does not exist: {module_dir}"]}

    for py_file in module_dir.rglob("*.py"):
        try:
            code = py_file.read_text(encoding="utf-8")
            ast.parse(code, filename=str(py_file))
        except SyntaxError as e:
            errors.append(f"Syntax error in {py_file.name}:{e.lineno}: {e.msg}")
        except Exception as e:
            errors.append(f"Parse error in {py_file.name}: {str(e)}")

    return {"errors": errors, "status": "PASS" if not errors else "FAIL"}


if __name__ == "__main__":
    import sys
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
    res = validate_module_syntax(target)
    if res["status"] == "FAIL":
        print("SYNTAX VALIDATION FAILED:")
        for err in res["errors"]:
            print(f" - {err}")
        sys.exit(1)
    print("SYNTAX VALIDATION PASSED")
