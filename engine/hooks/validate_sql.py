"""
Hook: Validate SQL Queries with SQLGlot
Scans generated code for embedded SQL and verifies syntax correctness via SQLGlot.
"""

import ast
import re
from pathlib import Path

import sqlglot

SQL_START = re.compile(
    r"\s*(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|CREATE\s+TABLE|ALTER\s+TABLE)\b", re.IGNORECASE
)


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    """AST ids of PEP 257 docstring constants on modules, classes, and functions."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return ids


def extract_sql_literals(source: str) -> tuple[list[tuple[int, str]], list[int]]:
    """Return ((line, sql) for SQL string constants, [lines of SQL built with f-strings]).

    Uses the Python AST so a literal is taken whole; a quote regex cut
    \"\"\"... CHECK (status IN ('a', 'b'))\"\"\" at the first inner quote and flagged valid SQL.
    Module/class/function docstrings are ignored so prose starting with "Select ..." is not parsed as SQL.
    Unparseable files return nothing here: the syntax gate already fails them.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [], []
    docstring_ids = _docstring_node_ids(tree)
    fstring_parts = {
        id(v) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for v in node.values
    }
    literals: list[tuple[int, str]] = []
    fstring_lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            head = "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
            if SQL_START.match(head):
                fstring_lines.append(node.lineno)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in fstring_parts
            and id(node) not in docstring_ids
            and SQL_START.match(node.value)
        ):
            literals.append((node.lineno, node.value.strip()))
    return literals, fstring_lines


def sql_parse_error(sql: str) -> str:
    """'' when SQLGlot parses the statement (placeholders replaced by dummy values), else the error."""
    try:
        sqlglot.parse_one(sql.replace("?", "1").replace("%s", "'val'"))
        return ""
    except Exception as e:  # noqa: BLE001 — SQLGlot raises more than SqlglotError on odd input; all mean "does not parse"
        return str(e)


def validate_module_sql(module_dir: Path) -> dict[str, list[str]]:
    errors = []
    if not module_dir.exists():
        return {"errors": [f"Directory {module_dir} not found"], "status": "FAIL"}

    for py_file in module_dir.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        literals, fstring_lines = extract_sql_literals(content)
        for _, clean_sql in literals:
            err = sql_parse_error(clean_sql)
            if err:
                errors.append(f"SQLGlot validation error in {py_file.name}: {err} | Query: {clean_sql[:50]}...")
        for line in fstring_lines:
            errors.append(f"SQL built with an f-string in {py_file.name}:{line} (use ? / %s placeholders)")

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
