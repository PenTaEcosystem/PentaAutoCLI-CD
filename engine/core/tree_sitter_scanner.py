"""
Tree-sitter AST Scanner
Extracts functions, classes, calls, imports, and embedded SQL queries from source code.
Supports Python (.py) and JavaScript / TypeScript (.js, .jsx, .ts, .tsx).
Runs 100% locally with 0% token consumption.
"""

import re
from pathlib import Path
from typing import Any

import tree_sitter_javascript
import tree_sitter_python
from tree_sitter import Language, Parser

try:
    from engine.core.source_text import read_source
except ImportError:
    from core.source_text import read_source


import sys

sys.setrecursionlimit(50000)

# Initialize Languages and Parsers
PY_LANGUAGE = Language(tree_sitter_python.language())
JS_LANGUAGE = Language(tree_sitter_javascript.language())

SQL_KEYWORD_REGEX = re.compile(
    r"\b(SELECT\s+.*?\s+FROM|INSERT\s+(?:OR\s+REPLACE\s+)?INTO|UPDATE\s+.*?\s+SET|DELETE\s+FROM|CREATE\s+(?:INDEX|TABLE)|ALTER\s+TABLE)\b",
    re.IGNORECASE | re.DOTALL,
)

# Legacy stacks common in Japanese enterprise systems: (language, function/method regex, class/program regex).
# shortcut: line regexes only find names for slicing (the coding agent reads the full source);
# upgrade to tree-sitter-java / tree-sitter-c-sharp grammars when call graphs or dead-code are needed there.
_JAVA_FN = r"^\s*(?:(?:public|protected|private|static|final|synchronized|abstract|native)\s+)+[\w<>\[\],.? ]+?\s+(\w+)\s*\("
_CS_FN = r"^\s*(?:(?:public|protected|private|internal|static|virtual|override|async|sealed|abstract|partial)\s+)+[\w<>\[\],.? ]+?\s+(\w+)\s*\("
_VB_FN = r"^\s*(?:(?:Public|Private|Friend|Protected|Shared|Static|Overrides|Overridable)\s+)*(?:Sub|Function|Property\s+(?:Get|Let|Set))\s+(\w+)"
_VB_CLS = r"^\s*(?:(?:Public|Private|Friend)\s+)?(?:Class|Module)\s+(\w+)"
_COBOL_FN = r"^.{6} {1,4}([A-Z0-9][A-Z0-9-]*)(?:\s+SECTION)?\.\s*$"  # paragraph/section names in area A
_PAS_FN = r"^\s*(?:class\s+)?(?:procedure|function|constructor|destructor)\s+([\w.]+)"
_PLSQL_FN = r"\b(?:PROCEDURE|FUNCTION)\s+([\w.$#]+)"
_RUBY_FN = r"^\s*def\s+(?:self\.)?(\w+[?!=]?)"
# Vue SFC script (options or composition API): `name() {`, `function name(`, `const name = (...) =>`.
_VUE_FN = r"^\s*(?:export\s+)?(?:(?:async\s+)?(?:function\s+)?|(?:const|let)\s+)(\w+)\s*(?:=\s*(?:async\s*)?)?\([^)]*\)\s*(?:=>|\{)"
_GO_FN = r"^\s*func\s+(?:\([^)]*\)\s*)?(\w+)"
_RUST_FN = r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+(\w+)"
_KOTLIN_FN = r"^\s*(?:(?:public|private|protected|internal|override|suspend|inline|open|abstract)\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)"
LEGACY_LANGUAGES = {
    ".rb": ("ruby", _RUBY_FN, r"^\s*(?:class|module)\s+([A-Z][\w:]*)"),
    ".vue": ("vue", _VUE_FN, r"\bname:\s*['\"](\w+)['\"]"),
    ".go": ("go", _GO_FN, r"^\s*type\s+(\w+)\s+(?:struct|interface)\b"),
    ".rs": ("rust", _RUST_FN, r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+(\w+)"),
    ".kt": ("kotlin", _KOTLIN_FN, r"\b(?:class|interface|object)\s+(\w+)"),
    ".java": ("java", _JAVA_FN, r"\b(?:class|interface|enum)\s+(\w+)"),
    ".jsp": ("jsp", _JAVA_FN, r"\b(?:class|interface)\s+(\w+)"),
    ".cs": ("csharp", _CS_FN, r"\b(?:class|interface|struct|enum)\s+(\w+)"),
    ".vb": ("vbnet", _VB_FN, _VB_CLS),
    ".bas": ("vb6", _VB_FN, _VB_CLS),
    ".cls": ("vb6", _VB_FN, _VB_CLS),
    ".frm": ("vb6", _VB_FN, _VB_CLS),
    ".asp": ("asp", _VB_FN, _VB_CLS),
    ".cbl": ("cobol", _COBOL_FN, r"PROGRAM-ID\.\s*([\w-]+)"),
    ".cob": ("cobol", _COBOL_FN, r"PROGRAM-ID\.\s*([\w-]+)"),
    ".cpy": ("cobol", _COBOL_FN, r"PROGRAM-ID\.\s*([\w-]+)"),
    ".pas": ("delphi", _PAS_FN, r"(\w+)\s*=\s*class\b"),
    ".dpr": ("delphi", _PAS_FN, r"(\w+)\s*=\s*class\b"),
    ".sql": ("plsql", _PLSQL_FN, r"\bPACKAGE\s+(?:BODY\s+)?([\w.$#]+)"),
    ".pls": ("plsql", _PLSQL_FN, r"\bPACKAGE\s+(?:BODY\s+)?([\w.$#]+)"),
    ".pkb": ("plsql", _PLSQL_FN, r"\bPACKAGE\s+(?:BODY\s+)?([\w.$#]+)"),
    ".pks": ("plsql", _PLSQL_FN, r"\bPACKAGE\s+(?:BODY\s+)?([\w.$#]+)"),
}
_LEGACY_RE = {
    ext: (lang, re.compile(fn, re.IGNORECASE), re.compile(cls, re.IGNORECASE))
    for ext, (lang, fn, cls) in LEGACY_LANGUAGES.items()
}
SCANNED_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".php", *LEGACY_LANGUAGES}

IGNORED_DIR_NAMES = {
    "node_modules", ".git", "android", "ios", "dist", "build", ".venv",
    "venv", "__pycache__", ".pytest_cache", ".next", "storage", "coverage",
    "vendor", "static/lib", "l10n", "locale", "po"
}


def _clean_string_literal(raw_bytes: bytes) -> str:
    raw = raw_bytes.decode("utf-8", errors="replace").strip()
    if len(raw) >= 6 and (raw.startswith(('"""', "'''"))):
        return raw[3:-3].strip()
    if len(raw) >= 2 and (raw.startswith(('"', "'", "`"))):
        return raw[1:-1].strip()
    return raw


class TreeSitterScanner:
    def __init__(self):
        self.py_parser = Parser(PY_LANGUAGE)
        self.js_parser = Parser(JS_LANGUAGE)

    def scan_file(self, file_path: Path) -> dict[str, Any]:
        """Scan a single Python, JS/TS, or PHP file and return structural metadata."""
        suffix = file_path.suffix.lower()
        if suffix not in SCANNED_SUFFIXES:
            return {}

        # Skip minified, bundle, or gigantic files (> 500 KB)
        try:
            st = file_path.stat()
            if st.st_size > 500 * 1024 or ".min." in file_path.name or ".bundle." in file_path.name:
                return {}
            content_str = read_source(file_path)
            content_bytes = content_str.encode("utf-8")  # tree-sitter offsets must match content_str
        except OSError as e:  # read_source never raises on bad bytes (it falls back to errors="replace")
            return {"error": str(e), "path": str(file_path)}

        if suffix in _LEGACY_RE:
            return self._extract_legacy(content_str, file_path, *_LEGACY_RE[suffix])
        if suffix == ".py":
            tree = self.py_parser.parse(content_bytes)
            return self._extract_python(tree.root_node, content_bytes, content_str, file_path)
        elif suffix == ".php":
            return self._extract_php(content_str, file_path)
        else:
            tree = self.js_parser.parse(content_bytes)
            return self._extract_javascript(tree.root_node, content_bytes, content_str, file_path)

    def _extract_legacy(
        self, content_str: str, file_path: Path, language: str, fn_re: "re.Pattern[str]", cls_re: "re.Pattern[str]"
    ) -> dict[str, Any]:
        """Name-level structure for legacy languages (same output shape as _extract_php)."""
        imports: list[str] = []
        classes: list[str] = []
        functions: list[dict[str, Any]] = []
        embedded_sql: list[dict[str, Any]] = []
        seen = set()
        lines = content_str.splitlines()
        if language == "vue":
            # Only inspect <script> blocks in Vue SFCs so <template>/<style> markup never yields fake functions.
            in_script = False
            filtered: list[str] = []
            for ln in lines:
                low = ln.lower()
                if "<script" in low:
                    in_script = True
                    filtered.append("")
                    continue
                if "</script>" in low:
                    in_script = False
                    filtered.append("")
                    continue
                filtered.append(ln if in_script else "")
            lines = filtered
        for idx, line in enumerate(lines):
            line_strip = line.strip()
            imp = re.match(r"(?:import|using)\s+(?:static\s+)?([\w.]+)\s*;", line_strip)
            if imp:
                imports.append(imp.group(1).split(".")[-1])
            cls = cls_re.search(line)
            if cls and cls.group(1) not in classes:
                classes.append(cls.group(1))
            fn = fn_re.search(line)
            if fn and fn.group(1) not in seen and fn.group(1).lower() not in {"if", "for", "while", "switch", "catch", "return", "new"}:
                seen.add(fn.group(1))
                functions.append({
                    "name": fn.group(1),
                    "start_line": idx + 1,
                    "end_line": idx + 1,
                    "is_dead_candidate": False,
                    "embedded_sqls": [],
                })
            if SQL_KEYWORD_REGEX.search(line_strip):
                embedded_sql.append({"raw_sql": line_strip, "line": idx + 1})
        return {
            "path": str(file_path),
            "language": language,
            "imports": imports,
            "classes": classes,
            "functions": functions,
            "embedded_sql": embedded_sql,
        }

    def _extract_php(self, content_str: str, file_path: Path) -> dict[str, Any]:
        """Extract PHP classes, functions/methods, imports, and embedded SQL."""
        imports = []
        classes = []
        functions = []
        embedded_sql = []

        lines = content_str.splitlines()
        for idx, line in enumerate(lines):
            line_strip = line.strip()

            if line_strip.startswith("use ") and line_strip.endswith(";"):
                use_target = line_strip[4:-1].strip()
                if "{" not in use_target:
                    imports.append(use_target.split("\\")[-1])

            class_match = re.search(r"\b(?:class|trait|interface|enum)\s+([a-zA-Z0-9_]+)", line_strip)
            if class_match:
                classes.append(class_match.group(1))

            fn_match = re.search(r"\b(?:public\s+|protected\s+|private\s+|static\s+)*function\s+([a-zA-Z0-9_]+)\s*\(", line_strip)
            if fn_match:
                fn_name = fn_match.group(1)
                functions.append({
                    "name": fn_name,
                    "start_line": idx + 1,
                    "end_line": idx + 10,
                    "is_dead_candidate": False,
                    "embedded_sqls": [],
                })

            for m in SQL_KEYWORD_REGEX.finditer(line_strip):
                embedded_sql.append({
                    "raw_sql": line_strip,
                    "line": idx + 1,
                })

        return {
            "path": str(file_path),
            "language": "php",
            "imports": imports,
            "classes": classes,
            "functions": functions,
            "embedded_sql": embedded_sql,
        }

    def _extract_python(
        self, root_node, content_bytes: bytes, content_str: str, file_path: Path
    ) -> dict[str, Any]:
        functions: list[dict[str, Any]] = []
        classes: list[dict[str, Any]] = []
        imports: list[str] = []
        embedded_sql: list[dict[str, Any]] = []

        # Stack-based iterative traversal to guarantee 0% RecursionError on deeply nested trees
        stack = [(root_node, None)]
        while stack:
            node, current_class = stack.pop()

            if node.type in ["import_statement", "import_from_statement"]:
                raw_imp = content_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
                imports.append(raw_imp.strip())

            elif node.type == "class_definition":
                class_name_node = node.child_by_field_name("name")
                name = (
                    content_bytes[class_name_node.start_byte : class_name_node.end_byte].decode("utf-8", errors="replace")
                    if class_name_node
                    else "AnonymousClass"
                )
                classes.append({
                    "name": name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "methods": [],
                })
                for child in reversed(node.children):
                    stack.append((child, name))
                continue

            elif node.type == "function_definition":
                fn_name_node = node.child_by_field_name("name")
                name = (
                    content_bytes[fn_name_node.start_byte : fn_name_node.end_byte].decode("utf-8", errors="replace")
                    if fn_name_node
                    else "anonymous_fn"
                )
                params_node = node.child_by_field_name("parameters")
                params = (
                    content_bytes[params_node.start_byte : params_node.end_byte].decode("utf-8", errors="replace")
                    if params_node
                    else "()"
                )

                calls = []
                sqls_in_fn = []

                sub_stack = [node]
                while sub_stack:
                    sub_node = sub_stack.pop()
                    if sub_node.type == "call":
                        fn_child = sub_node.child_by_field_name("function")
                        if fn_child:
                            call_name = content_bytes[fn_child.start_byte : fn_child.end_byte].decode("utf-8", errors="replace")
                            calls.append(call_name)
                    elif sub_node.type in ["string", "concatenated_string"]:
                        raw_str = content_bytes[sub_node.start_byte : sub_node.end_byte]
                        cleaned = _clean_string_literal(raw_str)
                        if SQL_KEYWORD_REGEX.search(cleaned):
                            sqls_in_fn.append(cleaned)
                            embedded_sql.append({
                                "line": sub_node.start_point[0] + 1,
                                "raw_query": cleaned,
                                "function": name,
                            })
                    sub_stack.extend(reversed(sub_node.children))

                fn_info = {
                    "name": name,
                    "class": current_class,
                    "params": params,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "calls": sorted(set(calls)),
                    "embedded_sqls": sqls_in_fn,
                    "is_dead_candidate": name.startswith(("unused_", "deprecated_")) or "unused" in name.lower() or "old_" in name.lower()
                }

                if current_class:
                    for cls in classes:
                        if cls["name"] == current_class:
                            cls["methods"].append(name)
                functions.append(fn_info)

            for child in reversed(node.children):
                stack.append((child, current_class))

        return {
            "path": str(file_path),
            "language": "python",
            "imports": imports,
            "classes": classes,
            "functions": functions,
            "embedded_sql": embedded_sql,
        }

    def _extract_javascript(
        self, root_node, content_bytes: bytes, content_str: str, file_path: Path
    ) -> dict[str, Any]:
        functions: list[dict[str, Any]] = []
        classes: list[dict[str, Any]] = []
        imports: list[str] = []
        embedded_sql: list[dict[str, Any]] = []

        # Stack-based iterative traversal to guarantee 0% RecursionError
        stack = [(root_node, None)]
        while stack:
            node, current_class = stack.pop()

            if node.type in ["import_statement", "import_declaration"]:
                raw_imp = content_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
                imports.append(raw_imp.strip())

            elif node.type == "class_declaration":
                name_node = node.child_by_field_name("name")
                cls_name = (
                    content_bytes[name_node.start_byte : name_node.end_byte].decode("utf-8", errors="replace")
                    if name_node
                    else "AnonymousClass"
                )
                classes.append({
                    "name": cls_name,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "methods": [],
                })
                for child in reversed(node.children):
                    stack.append((child, cls_name))
                continue

            elif node.type in ["method_definition", "function_declaration"]:
                name_node = node.child_by_field_name("name")
                fn_name = (
                    content_bytes[name_node.start_byte : name_node.end_byte].decode("utf-8", errors="replace").strip()
                    if name_node
                    else "anonymous"
                )
                if fn_name in {"if", "for", "while", "switch", "catch", "try", "return", "anonymous", ""}:
                    for child in reversed(node.children):
                        stack.append((child, current_class))
                    continue

                params_node = node.child_by_field_name("parameters")
                params = (
                    content_bytes[params_node.start_byte : params_node.end_byte].decode("utf-8", errors="replace")
                    if params_node
                    else "()"
                )

                calls = []
                sqls_in_fn = []

                sub_stack = [node]
                while sub_stack:
                    sub_node = sub_stack.pop()
                    if sub_node.type == "call_expression":
                        fn_child = sub_node.child_by_field_name("function")
                        if fn_child:
                            call_name = content_bytes[fn_child.start_byte : fn_child.end_byte].decode("utf-8", errors="replace")
                            calls.append(call_name)
                    elif sub_node.type in ["string", "template_string"]:
                        raw_str = content_bytes[sub_node.start_byte : sub_node.end_byte]
                        cleaned = _clean_string_literal(raw_str)
                        if SQL_KEYWORD_REGEX.search(cleaned):
                            sqls_in_fn.append(cleaned)
                            embedded_sql.append({
                                "line": sub_node.start_point[0] + 1,
                                "raw_query": cleaned,
                                "function": fn_name,
                            })
                    sub_stack.extend(reversed(sub_node.children))

                fn_info = {
                    "name": fn_name,
                    "class": current_class,
                    "params": params,
                    "start_line": node.start_point[0] + 1,
                    "end_line": node.end_point[0] + 1,
                    "calls": sorted(set(calls)),
                    "embedded_sqls": sqls_in_fn,
                    "is_dead_candidate": fn_name.startswith(("unused_", "deprecated_")) or "unused" in fn_name.lower() or "old_" in fn_name.lower()
                }

                if current_class:
                    for cls in classes:
                        if cls["name"] == current_class:
                            cls["methods"].append(fn_name)
                functions.append(fn_info)

            elif node.type == "variable_declarator":
                name_node = node.child_by_field_name("name")
                val_node = node.child_by_field_name("value")
                if name_node and val_node and val_node.type in ["arrow_function", "function_expression", "function"]:
                    fn_name = content_bytes[name_node.start_byte : name_node.end_byte].decode("utf-8", errors="replace").strip()
                    if fn_name and fn_name.isidentifier() and fn_name not in {"if", "for", "while", "switch", "catch"}:
                        params_node = val_node.child_by_field_name("parameters")
                        params = (
                            content_bytes[params_node.start_byte : params_node.end_byte].decode("utf-8", errors="replace")
                            if params_node
                            else "()"
                        )
                        functions.append({
                            "name": fn_name,
                            "class": current_class,
                            "params": params,
                            "start_line": node.start_point[0] + 1,
                            "end_line": node.end_point[0] + 1,
                            "calls": [],
                            "embedded_sqls": [],
                            "is_dead_candidate": fn_name.startswith(("unused_", "deprecated_"))
                        })

            elif node.type in ["string", "template_string"] and not current_class:
                raw_str = content_bytes[node.start_byte : node.end_byte]
                cleaned = _clean_string_literal(raw_str)
                if SQL_KEYWORD_REGEX.search(cleaned):
                    embedded_sql.append({
                        "line": node.start_point[0] + 1,
                        "raw_query": cleaned,
                        "function": "top_level",
                    })

            for child in reversed(node.children):
                stack.append((child, current_class))

        return {
            "path": str(file_path),
            "language": "javascript",
            "imports": imports,
            "classes": classes,
            "functions": functions,
            "embedded_sql": embedded_sql,
        }

    def scan_directory(self, root_dir: Path, max_files: int = 1200) -> list[dict[str, Any]]:
        results = []
        count = 0
        for p in root_dir.rglob("*"):
            if p.is_file() and p.suffix.lower() in SCANNED_SUFFIXES:
                if any(ign in p.parts for ign in IGNORED_DIR_NAMES):
                    continue
                info = self.scan_file(p)
                if info and not info.get("error"):
                    results.append(info)
                    count += 1
                    if count >= max_files:
                        break
        return results
