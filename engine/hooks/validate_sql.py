"""
Hook: Validate SQL Queries with SQLGlot
Scans generated code for embedded SQL and verifies syntax correctness via SQLGlot.
"""

from pathlib import Path
import re
from typing import Dict, List
import sqlglot


SQL_LITERAL_PATTERN = re.compile(
    r"""(?i)(?:\"\"\"|\'\'\'|\"|\')\s*((?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|CREATE\s+TABLE|ALTER\s+TABLE)\b.*?)(?:\"\"\"|\'\'\'|\"|\')""",
    re.DOTALL,
)


def validate_module_sql(module_dir: Path) -> Dict[str, List[str]]:
    errors = []
    if not module_dir.exists():
        return {"errors": [f"Directory {module_dir} not found"], "status": "FAIL"}

    for py_file in module_dir.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        matches = SQL_LITERAL_PATTERN.findall(content)
        for raw in matches:
            clean_sql = raw.strip()
            # Replace parameter placeholders ? and %s with mock values for validation
            test_sql = clean_sql.replace("?", "1").replace("%s", "'val'")
            try:
                sqlglot.parse_one(test_sql)
            except Exception as e:
                errors.append(f"SQLGlot validation error in {py_file.name}: {str(e)} | Query: {clean_sql[:50]}...")

    return {"errors": errors, "status": "PASS" if not errors else "FAIL"}


if __name__ == "__main__":
    import sys
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
    res = validate_module_sql(target)
    if res["status"] == "FAIL":
        print("SQL VALIDATION FAILED:")
        for err in res["errors"]:
            print(f" - {err}")
        sys.exit(1)
    print("SQL VALIDATION PASSED")
