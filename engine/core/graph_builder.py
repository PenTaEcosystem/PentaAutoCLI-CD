"""
Graph Builder
Merges Tree-sitter Code Call Graph + SQLGlot Data Lineage Graph into architecture_graph.json
Identifies feature modules/clusters and dependency ordering.
Supports both external DDL schema files and embedded DDL queries.
"""

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import networkx as nx

try:
    from engine.core.module_splitter import (
        find_packages,
        ident,
        known_unit_deps,
        lang_family,
        non_migration_reason,
        resolve_false_cycles,
        split_modules,
        suggest_cuts,
    )
    from engine.core.odoo_full_scanner import OdooFullAstScanner
    from engine.core.sqlglot_scanner import SQLGlotScanner
    from engine.core.tree_sitter_scanner import IGNORED_DIR_NAMES, TreeSitterScanner
except ImportError:
    from core.module_splitter import (
        find_packages,
        ident,
        known_unit_deps,
        lang_family,
        non_migration_reason,
        resolve_false_cycles,
        split_modules,
        suggest_cuts,
    )
    from core.odoo_full_scanner import OdooFullAstScanner
    from core.sqlglot_scanner import SQLGlotScanner
    from core.tree_sitter_scanner import IGNORED_DIR_NAMES, TreeSitterScanner

# shortcut: hard cap keeps a 50k-file repo scan bounded; raise it (or stream modules) for bigger monoliths.
MAX_SCAN_FILES = 20000

_GENERIC_FN_NAMES = {
    "constructor", "render", "init", "setup", "load", "get", "set", "run", "main",
    "create", "update", "delete", "destroy", "save", "find", "index", "show", "new",
    "edit", "call", "apply", "bind", "close", "open", "start", "stop", "reset",
    "clear", "parse", "format", "validate", "check", "handle", "process", "execute",
    "perform", "initialize", "tostring", "valueof", "default", "build", "fetch",
    "mounted", "created", "computed", "watch", "data", "methods", "emit", "on", "off",
}

_RAILS_CREATE_TABLE_RE = re.compile(r'^\s*create_table\s+["\']([a-zA-Z0-9_]+)["\']')
_RAILS_COLUMN_RE = re.compile(r'^\s*t\.([a-zA-Z0-9_]+)\s+["\']([a-zA-Z0-9_]+)["\']')
_RAILS_FK_RE = re.compile(
    r'^\s*add_foreign_key\s+["\']([a-zA-Z0-9_]+)["\']\s*,\s*["\']([a-zA-Z0-9_]+)["\'](?:.*?column:\s*["\']([a-zA-Z0-9_]+)["\'])?'
)
_RAILS_TABLE_NAME_RE = re.compile(r'self\.table_name\s*=\s*["\']([a-zA-Z0-9_]+)["\']')


def _rails_table_candidates(rel_path: Path) -> list[str]:
    """Candidate Rails table names for an ActiveRecord model path (e.g. app/models/channel/whatsapp.rb)."""
    parts = [p.lower() for p in rel_path.parts]
    if "models" not in parts:
        return []
    sub = parts[parts.index("models") + 1 :]
    if not sub:
        return []
    sub[-1] = Path(sub[-1]).stem
    stem = sub[-1]
    joined = "_".join(sub)
    cands = []
    for base in (joined, stem):
        cands.append(base)
        cands.append(f"{base}s")
        if base.endswith("y") and len(base) > 2:
            cands.append(f"{base[:-1]}ies")
        if base.endswith(("s", "x", "z", "ch", "sh")):
            cands.append(f"{base}es")
    return list(dict.fromkeys(cands))


def _parse_rails_schema(root_dir: Path) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], dict[str, set[str]]]:
    """Parse Rails db/schema.rb (0% token) and attach tables to ActiveRecord model files."""
    schema_rb = root_dir / "db" / "schema.rb"
    if not schema_rb.is_file():
        return {}, [], {}
    try:
        lines = schema_rb.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}, [], {}

    tables: dict[str, dict[str, Any]] = {}
    relationships: list[dict[str, Any]] = []
    cur_table: str | None = None
    for ln in lines:
        m = _RAILS_CREATE_TABLE_RE.match(ln)
        if m:
            cur_table = m.group(1).lower()
            tables[cur_table] = {"name": cur_table, "columns": [{"name": "id", "type": "BIGINT", "pk": True}]}
            continue
        if cur_table:
            if ln.strip() == "end":
                cur_table = None
                continue
            cm = _RAILS_COLUMN_RE.match(ln)
            if cm and cm.group(1) != "index":
                tables[cur_table]["columns"].append({"name": cm.group(2), "type": cm.group(1).upper()})
            continue
        fkm = _RAILS_FK_RE.match(ln)
        if fkm:
            from_t, to_t = fkm.group(1).lower(), fkm.group(2).lower()
            col = fkm.group(3) or f"{to_t.removesuffix('s')}_id"
            relationships.append({"from_table": from_t, "from_col": col, "to_table": to_t})

    file_tables: dict[str, set[str]] = {}
    if tables:
        for base in (root_dir / "app" / "models", root_dir / "enterprise" / "app" / "models"):
            if not base.is_dir():
                continue
            for rb in base.rglob("*.rb"):
                if not rb.is_file():
                    continue
                rel = rb.relative_to(root_dir)
                rel_str = str(rel)
                matched: set[str] = set()
                try:
                    txt = rb.read_text(encoding="utf-8", errors="replace")
                    tm = _RAILS_TABLE_NAME_RE.search(txt)
                    if tm and tm.group(1).lower() in tables:
                        matched.add(tm.group(1).lower())
                except OSError:
                    pass
                if not matched:
                    for cand in _rails_table_candidates(rel):
                        if cand in tables:
                            matched.add(cand)
                            break
                if matched:
                    file_tables.setdefault(rel_str, set()).update(matched)
    return tables, relationships, file_tables


class GraphBuilder:
    def __init__(self, root_dir: Path, schema_file: Path | None = None, target_module: str | None = None):
        self.root_dir = root_dir
        self.schema_file = schema_file
        self.target_module = target_module.strip().lower() if target_module else None
        self.ts_scanner = TreeSitterScanner()
        self.sql_scanner = SQLGlotScanner()
        self.graph = nx.DiGraph()
        self.packages: dict[str, tuple[str, list[str]]] = {}  # filled by build(): see find_packages

    def _determine_module_name(self, rel_path: Path) -> str:
        parts = rel_path.parts
        if not parts:
            return "root"
        # A build manifest (pom.xml, package.json, Cargo.toml, __manifest__.py...) names the real unit: deepest wins.
        for parent in rel_path.parents:
            package = self.packages.get(parent.as_posix())
            if package:
                return ident(package[0])
        # Support modular Laravel: src/app/Modules/<Mod>/... or app/Modules/<Mod>/...
        if len(parts) > 3 and parts[0] == "src" and parts[1] == "app" and parts[2] == "Modules":
            return parts[3].lower()
        if len(parts) > 2 and parts[0] == "app" and parts[1] == "Modules":
            return parts[2].lower()
        # Support Spec-Driven projects (e.g. specs/<timestamp>-<name>/...)
        if parts[0] == "specs" and len(parts) > 1:
            clean = re.sub(r"^[0-9]+-[0-9]+-", "", parts[1]).replace("-", "_").lower()
            return clean or parts[1].replace("-", "_").lower()
        # Plugin/addon monorepos (ERP addons, packages, apps): addons/<mod>/..., odoo/addons/<mod>/..., packages/<mod>/...
        if parts[0] == "odoo" and len(parts) > 3 and parts[1] == "addons":
            return parts[2]
        if parts[0] in ["addons", "modules", "packages", "apps", "plugins"] and len(parts) > 2:
            return parts[1]
        if parts[0] == "src" and len(parts) > 2:
            return parts[1]  # e.g., src/database/foo.js -> database
        if parts[0] == "src" and len(parts) == 2:
            return rel_path.stem
        if len(parts) > 1:
            return parts[0]
        # Root level files
        stem = rel_path.stem.lower()
        if stem in ["app", "index"]:
            return "app"
        if "config" in stem or stem.startswith("."):
            return "config"
        return stem

    def build(self) -> dict[str, Any]:
        """Perform full scan and build consolidated architecture graph."""
        self.graph.clear()
        self.packages = find_packages(self.root_dir, IGNORED_DIR_NAMES)

        # Same scan for every kind of legacy system (ERP addons, Java/COBOL/VB monoliths, PHP, JS...).
        # A targeted re-run only scans that module's folder when it can be located.
        module_dirs = [
            self.root_dir / prefix / self.target_module
            for prefix in ("addons", "odoo/addons", "modules", "packages", "apps", "plugins", "")
        ] if self.target_module else []
        target_dir = next((d for d in module_dirs if d.is_dir()), None)
        code_results = self.ts_scanner.scan_directory(target_dir or self.root_dir, max_files=MAX_SCAN_FILES)

        # Support Spec-Driven repositories (e.g. specs/<feature>/... markdown specs)
        specs_dir = self.root_dir / "specs"
        if (not code_results or len(code_results) < 5) and specs_dir.exists() and specs_dir.is_dir():
            spec_subdirs = [d for d in specs_dir.iterdir() if d.is_dir() and not d.name.startswith(".")]
            for s_dir in sorted(spec_subdirs):
                clean_name = re.sub(r"^[0-9]+-[0-9]+-", "", s_dir.name).replace("-", "_").lower()
                if not clean_name:
                    clean_name = s_dir.name.replace("-", "_").lower()

                # Extract tables from data-model.md
                dm_file = s_dir / "data-model.md"
                mod_tables = []
                if dm_file.exists():
                    dm_text = dm_file.read_text(encoding="utf-8", errors="replace")
                    for line in dm_text.splitlines():
                        if "Bảng" in line or "Thay đổi" in line or "Table" in line:
                            matches = re.findall(r"`([a-zA-Z0-9_\.]+)`", line)
                            for m in matches:
                                t = m.split(".")[-1]
                                if t not in mod_tables and "_" in t:
                                    mod_tables.append(t)

                # Extract endpoints or functions from spec.md / tasks.md
                spec_file = s_dir / "spec.md"
                tasks_file = s_dir / "tasks.md"
                mod_functions = []
                for fpath in [spec_file, tasks_file]:
                    if fpath.exists():
                        stext = fpath.read_text(encoding="utf-8", errors="replace")
                        for m in re.finditer(r"(?:User Story|Task|Endpoint|API|AC)\s*[-:]?\s*([0-9A-Za-z_-]+)", stext):
                            fn_name = f"handle_{m.group(1).lower().replace('-', '_')}"
                            if fn_name not in mod_functions:
                                mod_functions.append(fn_name)

                if not mod_functions:
                    mod_functions = [f"process_{clean_name}", f"validate_{clean_name}", f"get_{clean_name}"]

                virtual_path = spec_file if spec_file.exists() else (dm_file if dm_file.exists() else s_dir / "requirements.md")
                if virtual_path.exists():
                    file_info = {
                        "path": str(virtual_path),
                        "language": "markdown_spec",
                        "functions": [{"name": fn, "is_dead_candidate": False, "embedded_sqls": []} for fn in mod_functions],
                        "classes": [clean_name.capitalize()],
                        "imports": [],
                        "tables": mod_tables
                    }
                    code_results.append(file_info)

        schema_results = (
            self.sql_scanner.parse_schema_file(self.schema_file)
            if self.schema_file and self.schema_file.exists()
            else {"tables": {}, "relationships": []}
        )

        # Check for Laravel migration tables (e.g. src/database/migrations or database/migrations)
        mig_dirs = [self.root_dir / "src" / "database" / "migrations", self.root_dir / "database" / "migrations"]
        for md in mig_dirs:
            if md.exists() and md.is_dir():
                for p in md.glob("*.php"):
                    try:
                        text = p.read_text(encoding="utf-8", errors="replace")
                        for m in re.finditer(r"Schema::create\(\s*[\'\"]([a-zA-Z0-9_\.]+)[\'\"]", text):
                            t = m.group(1).split(".")[-1]
                            if t not in schema_results["tables"]:
                                schema_results["tables"][t] = {
                                    "name": t,
                                    "columns": [
                                        {"name": "id", "type": "UUID", "pk": True},
                                        {"name": "created_at", "type": "TIMESTAMPTZ", "nullable": False},
                                        {"name": "updated_at", "type": "TIMESTAMPTZ", "nullable": False}
                                    ]
                                }
                    except OSError:  # unreadable migration file: skip it
                        continue

        # Register extracted spec tables into schema_results if present
        for fi in code_results:
            for t in fi.get("tables", []):
                if t not in schema_results["tables"]:
                    schema_results["tables"][t] = {
                        "name": t,
                        "columns": [
                            {"name": "id", "type": "UUID", "pk": True},
                            {"name": "name", "type": "TEXT", "nullable": False},
                            {"name": "status", "type": "TEXT", "nullable": False},
                            {"name": "created_at", "type": "TIMESTAMPTZ", "nullable": False}
                        ]
                    }

        # ORM frameworks declare tables in code, not SQL (Odoo: _name + fields.*). Without this every Odoo module
        # looked like "pure computation" and the coding agent was told not to add a database.
        file_tables: dict[str, set[str]] = {}
        odoo_addons = next((d for d in (self.root_dir / "addons", self.root_dir / "odoo" / "addons") if d.is_dir()), None)
        if odoo_addons and any(odoo_addons.glob("*/__manifest__.py")):
            odoo = OdooFullAstScanner(self.root_dir, self.root_dir).scan_all(quiet=True)
            for tbl, info in odoo["database"]["tables"].items():
                schema_results["tables"].setdefault(tbl, info)
                for f in info.get("files", []):
                    file_tables.setdefault(f, set()).add(tbl)
            schema_results.setdefault("relationships", []).extend(odoo["database"]["relationships"])

        # Rails ActiveRecord schema (db/schema.rb): attach real tables & FKs to Ruby models/modules.
        rails_tables, rails_rels, rails_file_tables = _parse_rails_schema(self.root_dir)
        for tbl, info in rails_tables.items():
            schema_results["tables"].setdefault(tbl, info)
        schema_results.setdefault("relationships", []).extend(rails_rels)
        for f_rel, tbls in rails_file_tables.items():
            file_tables.setdefault(f_rel, set()).update(tbls)

        # Tests, frontend assets, demo/populate data and translations are not modules to migrate.
        skipped_sources: dict[str, int] = {}
        kept_results = []
        for fi in code_results:
            if fi.get("language") == "markdown_spec":
                kept_results.append(fi)
                continue
            reason = non_migration_reason(str(Path(fi["path"]).relative_to(self.root_dir)))
            if reason:
                skipped_sources[reason] = skipped_sources.get(reason, 0) + 1
            else:
                kept_results.append(fi)
        code_results = kept_results

        modules: dict[str, dict[str, Any]] = {}
        all_functions: dict[tuple[str, str], list[str]] = defaultdict(list)
        file_to_module: dict[str, str] = {}

        # 1. Register database tables from schema_file in graph
        for table_name, t_info in schema_results.get("tables", {}).items():
            self.graph.add_node(f"table:{table_name}", type="table", data=t_info)

        for rel in schema_results.get("relationships", []):
            self.graph.add_edge(
                f"table:{rel['from_table']}",
                f"table:{rel['to_table']}",
                type="foreign_key",
                col=rel.get("from_col"),
            )

        # Migration-sized modules: known layouts first, then package tree / Louvain for anything too big.
        real_files = [
            str(Path(fi["path"]).relative_to(self.root_dir))
            for fi in code_results if Path(fi["path"]).is_file()
        ]
        assignment, reference_deps = split_modules(self.root_dir, real_files, self._determine_module_name, self.packages)

        # 2. Register files, functions and detect embedded DDL
        for file_info in code_results:
            file_path = Path(file_info["path"])
            rel_path = file_path.relative_to(self.root_dir)
            rel_str = str(rel_path)

            module_name = assignment.get(rel_str) or self._determine_module_name(rel_path)
            file_to_module[rel_str] = module_name

            if module_name not in modules:
                modules[module_name] = {
                    "name": module_name,
                    "files": [],
                    "functions": [],
                    "tables_accessed": set(),
                    "dead_code_candidates": [],
                    "dependencies": set(),
                }
            modules[module_name]["files"].append(rel_str)
            modules[module_name]["tables_accessed"].update(file_tables.get(rel_str, ()))

            file_node = f"file:{rel_str}"
            self.graph.add_node(file_node, type="file", module=module_name)

            src_fam = lang_family(rel_str)
            for fn in file_info.get("functions", []):
                fn_key = f"{rel_str}:{fn['name']}"
                all_functions[(src_fam, fn["name"])].append(fn_key)
                self.graph.add_node(fn_key, type="function", file=rel_str, **fn)
                self.graph.add_edge(file_node, fn_key, type="contains")
                modules[module_name]["functions"].append(fn["name"])

                if fn.get("is_dead_candidate"):
                    modules[module_name]["dead_code_candidates"].append(fn["name"])

                # Parse SQL queries inside function
                for raw_sql in fn.get("embedded_sqls", []):
                    # Check if it is a CREATE TABLE query
                    if "CREATE TABLE" in raw_sql.upper():
                        parsed_ddl = self.sql_scanner.parse_query(raw_sql)
                        for tbl in parsed_ddl.get("read_tables", []) + parsed_ddl.get("write_tables", []):
                            if tbl not in schema_results["tables"]:
                                schema_results["tables"][tbl] = {
                                    "raw_sql": parsed_ddl.get("normalized", raw_sql),
                                    "columns": [],
                                }
                                self.graph.add_node(f"table:{tbl}", type="table", data=schema_results["tables"][tbl])

                    parsed_sql = self.sql_scanner.parse_query(raw_sql)
                    for t in parsed_sql.get("read_tables", []):
                        modules[module_name]["tables_accessed"].add(t)
                        self.graph.add_edge(fn_key, f"table:{t}", type="reads_table")
                    for t in parsed_sql.get("write_tables", []):
                        modules[module_name]["tables_accessed"].add(t)
                        self.graph.add_edge(fn_key, f"table:{t}", type="writes_table")

        # 3. Connect function-to-function calls and imports (scoped within the same language family).
        module_families: dict[str, set[str]] = {
            m: {lang_family(f) for f in d["files"]} for m, d in modules.items()
        }
        for file_info in code_results:
            rel_str = str(Path(file_info["path"]).relative_to(self.root_dir))
            src_mod = file_to_module.get(rel_str, "root")
            src_fam = lang_family(rel_str)

            # Check imports for module dependencies (only to modules sharing the same language family)
            for imp in file_info.get("imports", []):
                for other_mod in modules:
                    if other_mod != src_mod and src_fam in module_families.get(other_mod, set()) and (
                        f"/{other_mod}/" in imp or imp.endswith(f"/{other_mod}") or f".{other_mod}." in f".{imp}."
                    ):
                        modules[src_mod]["dependencies"].add(other_mod)

            for fn in file_info.get("functions", []):
                src_key = f"{rel_str}:{fn['name']}"
                for called_fn in fn.get("calls", []):
                    if called_fn.lower() in _GENERIC_FN_NAMES:
                        continue
                    targets = all_functions.get((src_fam, called_fn), [])
                    # Only infer a cross-module dependency when the callee name is unambiguous in this language family.
                    if len(targets) == 1:
                        target_key = targets[0]
                        self.graph.add_edge(src_key, target_key, type="calls")
                        tgt_file = self.graph.nodes[target_key].get("file", "")
                        tgt_mod = file_to_module.get(tgt_file, "")
                        if src_mod and tgt_mod and src_mod != tgt_mod:
                            modules[src_mod]["dependencies"].add(tgt_mod)

        for src_mod, dst_mods in reference_deps.items():
            if src_mod in modules:
                modules[src_mod]["dependencies"].update(d for d in dst_mods if d in modules)

        # 3b. Drop dependency guesses the manifests contradict, and merge back cycles our own size split created.
        unit_of = {m: self._determine_module_name(Path(d["files"][0])) for m, d in modules.items() if d["files"]}
        files_by_unit: dict[str, list[str]] = defaultdict(list)
        for m, unit in unit_of.items():
            files_by_unit[unit].extend(modules[m]["files"])
        merged, dropped_deps = resolve_false_cycles(
            {m: d["dependencies"] for m, d in modules.items()}, unit_of,
            known_unit_deps(self.root_dir, files_by_unit, self.packages),
            {m: len(d["files"]) for m, d in modules.items()},
        )
        merged_cycles: dict[str, list[str]] = defaultdict(list)
        for old, new in sorted(merged.items()):
            merged_cycles[new].append(old)
        for new, olds in merged_cycles.items():
            target = modules.get(new) or {"name": new, "files": [], "functions": [], "tables_accessed": set(),
                                          "dead_code_candidates": [], "dependencies": set()}
            for old in olds:
                if old == new:
                    continue
                part = modules.pop(old)
                for key in ("files", "functions", "dead_code_candidates"):
                    target[key].extend(part[key])
                target["tables_accessed"] |= part["tables_accessed"]
                target["dependencies"] |= part["dependencies"]
            modules[new] = target
        for data in modules.values():
            data["dependencies"] = {merged.get(d, d) for d in data["dependencies"]} - {data["name"]}
        for rel, mod in file_to_module.items():
            if mod in merged:
                file_to_module[rel] = merged[mod]
                if self.graph.has_node(f"file:{rel}"):
                    self.graph.nodes[f"file:{rel}"]["module"] = merged[mod]

        # 3c. Cycles left are real: propose the cheapest dependencies to turn into interfaces (engineer decides).
        refs: dict[tuple[str, str], int] = defaultdict(int)
        for src_mod, dst_mods in reference_deps.items():
            for dst_mod, n in dst_mods.items():
                refs[(merged.get(src_mod, src_mod), merged.get(dst_mod, dst_mod))] += n
        cut_suggestions = suggest_cuts({m: d["dependencies"] for m, d in modules.items()}, refs)

        # 4. Serialize every module: choosing which ones to migrate is the pipeline's job, and it reports
        # what it skips (a silent cap here used to drop 25 of 40 modules without a word).
        candidate_modules = dict(modules)

        serializable_modules = {}
        for mod, data in candidate_modules.items():
            dedup_fns = list(dict.fromkeys(data["functions"]))
            dedup_dead = list(dict.fromkeys(data["dead_code_candidates"]))
            serializable_modules[mod] = {
                "name": data["name"],
                "files": sorted(dict.fromkeys(data["files"])),
                "functions": dedup_fns,
                "tables_accessed": sorted(data["tables_accessed"]),
                "dead_code_candidates": dedup_dead,
                "dependencies": sorted(data["dependencies"]),
            }

        total_fns = sum(len(m["functions"]) for m in serializable_modules.values())
        graph_export = {
            "summary": {
                "total_modules": len(serializable_modules),
                "total_files": len(code_results),
                "total_functions": total_fns,
                "total_tables": len(schema_results.get("tables", {})),
            },
            "modules": serializable_modules,
            "skipped_sources": skipped_sources,
            "merged_cycles": {new: olds for new, olds in sorted(merged_cycles.items())},
            "dropped_dependencies": dropped_deps,
            "cut_suggestions": cut_suggestions,
            "database": schema_results,
            "nodes": [
                {"id": n, **self.graph.nodes[n]}
                for n in self.graph.nodes
            ],
            "edges": [
                {"source": u, "target": v, **self.graph.edges[u, v]}
                for u, v in self.graph.edges
            ],
        }

        self._last_built = graph_export
        return graph_export

    def save_graph(self, output_path: Path, data: dict[str, Any] | None = None) -> dict[str, Any]:
        if data is None:
            data = getattr(self, "_last_built", None) or self.build()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data
