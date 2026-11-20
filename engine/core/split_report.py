"""
Pre-flight review of how a legacy repo will be cut into migration modules: run before spending any AI token.

Answers: how much code lands in modules vs skipped vs never scanned, whether a module mixes files from several
top-level units (addons/packages), which modules are suspiciously small or were cut by Louvain, how found
dependencies compare with the ones a manifest declares (Odoo __manifest__.py), and how many AI calls the rule
extraction will need per module.
"""

import ast
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

try:
    from engine.core.graph_builder import GraphBuilder
    from engine.core.module_splitter import MAX_MODULE_FILES, bounded_context_summary
    from engine.core.tree_sitter_scanner import IGNORED_DIR_NAMES, SCANNED_SUFFIXES
    from engine.spec_generator.rule_extractor import numbered_chunks
except ImportError:
    from core.graph_builder import GraphBuilder
    from core.module_splitter import MAX_MODULE_FILES, bounded_context_summary
    from core.tree_sitter_scanner import IGNORED_DIR_NAMES, SCANNED_SUFFIXES
    from spec_generator.rule_extractor import numbered_chunks

TINY_MODULE_FILES = 2
# Non-code assets that never carry business rules: not worth flagging as "unscanned".
ASSET_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".eot", ".map", ".po", ".pot", ".mo"}


def _manifest_depends(path: Path) -> list[str]:
    try:
        return list(ast.literal_eval(path.read_text(encoding="utf-8")).get("depends", []))
    except (ValueError, SyntaxError, OSError, AttributeError):
        return []


def split_report(repo_dir: Path) -> dict[str, Any]:
    builder = GraphBuilder(root_dir=repo_dir)
    graph = builder.build()
    modules = graph["modules"]
    unit_of = lambda rel: builder._determine_module_name(Path(rel))  # top-level unit: addon / package / folder

    all_files = [p for p in repo_dir.rglob("*") if p.is_file() and not any(part in IGNORED_DIR_NAMES for part in p.relative_to(repo_dir).parts)]
    assigned = {f for m in modules.values() for f in m["files"]}
    unscanned = Counter(
        p.suffix.lower() or p.name for p in all_files
        if p.suffix.lower() not in SCANNED_SUFFIXES and p.suffix.lower() not in ASSET_SUFFIXES
    )

    mod_deps = {name: set(mod["dependencies"]) & set(modules) for name, mod in modules.items()}
    bc = bounded_context_summary(sorted(modules), mod_deps)

    units: dict[str, list[str]] = defaultdict(list)
    mixed, rows = [], []
    for name, mod in modules.items():
        mod_units = {unit_of(f) for f in mod["files"]}
        if len(mod_units) > 1:
            mixed.append({"module": name, "units": sorted(mod_units)})
        for u in mod_units:
            units[u].append(name)
        cycle_peers = bc["cycle_peers"].get(name, [])
        rows.append({
            "module": name,
            "unit": min(mod_units) if len(mod_units) == 1 else "+".join(sorted(mod_units)),
            "files": len(mod["files"]),
            "functions": len(mod["functions"]),
            "tables": len(mod["tables_accessed"]),
            "deps": mod["dependencies"],
            "dag_clean": not cycle_peers,
            "cycle_peers": cycle_peers,
            "extraction_calls": len(numbered_chunks(repo_dir, mod["files"])),
            "louvain_cut": name.rsplit("_", 1)[-1].isdigit(),
            "file_list": mod["files"],
        })

    # Found dependencies at unit level vs the ones declared in manifests (only units present in this repo count).
    dep_check = []
    for unit, mods in sorted(units.items()):
        manifest = next((p for p in (repo_dir / "addons" / unit / "__manifest__.py", repo_dir / unit / "__manifest__.py") if p.exists()), None)
        if manifest is None:
            continue
        declared = {d for d in _manifest_depends(manifest) if d in units}
        found: set[str] = {unit_of(f) for m in mods for d in modules[m]["dependencies"] for f in modules[d]["files"]} - {unit}
        dep_check.append({"unit": unit, "declared": sorted(declared), "found_not_declared": sorted(found - declared),
                          "declared_not_found": sorted(declared - found)})

    return {
        "repo": str(repo_dir),
        "files_total": len(all_files),
        "files_in_modules": len(assigned),
        "skipped": graph.get("skipped_sources", {}),
        "unscanned_by_type": dict(unscanned.most_common()),
        "tables": len(graph.get("database", {}).get("tables", {})),
        "modules": sorted(rows, key=lambda r: (r["unit"], r["module"])),
        "mixed_modules": mixed,
        "tiny_modules": [r["module"] for r in rows if r["files"] <= TINY_MODULE_FILES],
        "louvain_modules": [r["module"] for r in rows if r["louvain_cut"]],
        "dag_clean": bc["dag_clean"],
        "cycle_groups": bc["cycle_groups"],
        "cyclic_modules": bc["cyclic_modules"],
        "dag_clean_modules": bc["dag_clean_modules"],
        "dependency_check": dep_check,
        "extraction_calls_total": sum(r["extraction_calls"] for r in rows),
        "max_module_files": MAX_MODULE_FILES,
    }
