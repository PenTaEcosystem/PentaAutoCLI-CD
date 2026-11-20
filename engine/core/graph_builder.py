"""
Graph Builder
Merges Tree-sitter Code Call Graph + SQLGlot Data Lineage Graph into architecture_graph.json
Identifies feature modules/clusters and dependency ordering.
Supports both external DDL schema files and embedded DDL queries.
"""

import json
import re
from pathlib import Path
from typing import Any

import networkx as nx

try:
    from engine.core.module_splitter import non_migration_reason, split_modules
    from engine.core.odoo_full_scanner import OdooFullAstScanner
    from engine.core.sqlglot_scanner import SQLGlotScanner
    from engine.core.tree_sitter_scanner import TreeSitterScanner
except ImportError:
    from core.module_splitter import non_migration_reason, split_modules
    from core.odoo_full_scanner import OdooFullAstScanner
    from core.sqlglot_scanner import SQLGlotScanner
    from core.tree_sitter_scanner import TreeSitterScanner

# shortcut: hard cap keeps a 50k-file repo scan bounded; raise it (or stream modules) for bigger monoliths.
MAX_SCAN_FILES = 20000


class GraphBuilder:
    def __init__(self, root_dir: Path, schema_file: Path | None = None, target_module: str | None = None):
        self.root_dir = root_dir
        self.schema_file = schema_file
        self.target_module = target_module.strip().lower() if target_module else None
        self.ts_scanner = TreeSitterScanner()
        self.sql_scanner = SQLGlotScanner()
        self.graph = nx.DiGraph()

    def _determine_module_name(self, rel_path: Path) -> str:
        parts = rel_path.parts
        if not parts:
            return "root"
        # Support modular Laravel: src/app/Modules/<Mod>/... or app/Modules/<Mod>/...
        if len(parts) > 3 and parts[0] == "src" and parts[1] == "app" and parts[2] == "Modules":
            return parts[3].lower()
        if len(parts) > 2 and parts[0] == "app" and parts[1] == "Modules":
            return parts[2].lower()
        # Support Spec-Driven projects (e.g. salto-ai-api-develop specs/<timestamp>-<name>/...)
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
        
        # Same scan for every kind of legacy system (ERP addons, Java/COBOL/VB monoliths, PHP, JS...).
        # A targeted re-run only scans that module's folder when it can be located.
        module_dirs = [
            self.root_dir / prefix / self.target_module
            for prefix in ("addons", "odoo/addons", "modules", "packages", "apps", "plugins", "")
        ] if self.target_module else []
        target_dir = next((d for d in module_dirs if d.is_dir()), None)
        code_results = self.ts_scanner.scan_directory(target_dir or self.root_dir, max_files=MAX_SCAN_FILES)

        # Support Spec-Driven repositories (e.g. salto-ai with specs/<feature>/... markdown specs)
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

        # Tests, frontend assets, demo/populate data and translations are not modules to migrate.
        skipped_sources: dict[str, int] = {}
        kept_results = []
        for fi in code_results:
            reason = non_migration_reason(str(Path(fi["path"]).relative_to(self.root_dir)))
            if reason:
                skipped_sources[reason] = skipped_sources.get(reason, 0) + 1
            else:
                kept_results.append(fi)
        code_results = kept_results

        modules: dict[str, dict[str, Any]] = {}
        all_functions: dict[str, dict[str, Any]] = {}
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
        assignment, reference_deps = split_modules(self.root_dir, real_files, self._determine_module_name)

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

            for fn in file_info.get("functions", []):
                fn_key = f"{rel_str}:{fn['name']}"
                all_functions[fn['name']] = fn_key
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

        # 3. Connect function-to-function calls and imports
        for file_info in code_results:
            rel_str = str(Path(file_info["path"]).relative_to(self.root_dir))
            src_mod = file_to_module.get(rel_str, "root")

            # Check imports for module dependencies
            for imp in file_info.get("imports", []):
                for other_mod in modules:
                    if other_mod != src_mod and (
                        f"/{other_mod}/" in imp or imp.endswith(f"/{other_mod}") or f".{other_mod}." in f".{imp}."
                    ):
                        modules[src_mod]["dependencies"].add(other_mod)

            for fn in file_info.get("functions", []):
                src_key = f"{rel_str}:{fn['name']}"
                for called_fn in fn.get("calls", []):
                    if called_fn in all_functions:
                        target_key = all_functions[called_fn]
                        self.graph.add_edge(src_key, target_key, type="calls")
                        tgt_file = self.graph.nodes[target_key].get("file", "")
                        tgt_mod = file_to_module.get(tgt_file, "")
                        if src_mod and tgt_mod and src_mod != tgt_mod:
                            modules[src_mod]["dependencies"].add(tgt_mod)

        for src_mod, dst_mods in reference_deps.items():
            if src_mod in modules:
                modules[src_mod]["dependencies"].update(d for d in dst_mods if d in modules)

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
