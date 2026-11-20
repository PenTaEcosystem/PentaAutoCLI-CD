"""
Turn a repository's file list into migration-sized modules and the dependencies between them.

1. Base grouping comes from known layouts (GraphBuilder._determine_module_name: addons/<m>, app/Modules/<m>, ...).
2. A group bigger than MAX_MODULE_FILES is split along its directory tree. Single-child chains such as
   src/main/java/jp/co/acme are skipped and the first branching level becomes the modules: that is the
   package structure of Java/C#/Kotlin and the feature folders of most other stacks.
3. A folder that is still too big and has no subfolders (one flat folder of 300 screens) is cut with Louvain
   community detection on the files' references to each other, so files that use each other stay together.

References are "file A mentions the class/file name that file B defines" (B's file stem), which works the same
for Java, C#, VB, COBOL copybooks, PHP and JS without a parser per language.
"""

import re
from collections import defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path

import networkx as nx
from networkx.algorithms.community import louvain_communities

try:
    from engine.core.source_text import read_source
except ImportError:
    from core.source_text import read_source

MAX_MODULE_FILES = 40
MAX_READ_BYTES = 500 * 1024
_WORD = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")


# Folders that hold no code to migrate: legacy tests (evidence, not modules), frontend assets, demo/perf data,
# translations, DB migrations. Matched on any path segment, so addons/sale/tests/ and src/test/java/ both count.
NON_MIGRATION_DIRS = {
    "tests": "tests", "test": "tests", "static": "frontend assets", "populate": "demo/populate data",
    "demo": "demo/populate data", "i18n": "translations", "migrations": "db migrations", "upgrades": "db migrations",
}


def non_migration_reason(rel_path: str) -> str:
    """Why a file is not part of any migration module ('' when it is)."""
    for part in Path(rel_path).parts[:-1]:
        if part.lower() in NON_MIGRATION_DIRS:
            return NON_MIGRATION_DIRS[part.lower()]
    return ""


def ident(name: str) -> str:
    """Module names become folders and Python import names: keep them identifiers."""
    s = re.sub(r"[^0-9A-Za-z_]+", "_", name).strip("_").lower() or "mod"
    return f"m_{s}" if s[0].isdigit() else s


def reference_edges(root: Path, rel_paths: Sequence[str]) -> dict[str, set[str]]:
    """file -> files it references by name. Ambiguous names (shared by >3 files, e.g. service.py) are ignored."""
    by_stem: dict[str, list[str]] = defaultdict(list)
    for rel in rel_paths:
        stem = Path(rel).stem
        if len(stem) >= 4:
            by_stem[stem].append(rel)
    targets = {stem: files for stem, files in by_stem.items() if len(files) <= 3}
    edges: dict[str, set[str]] = defaultdict(set)
    for rel in rel_paths:
        path = root / rel
        try:
            if path.stat().st_size > MAX_READ_BYTES:
                continue
            words = set(_WORD.findall(read_source(path)))
        except OSError:
            continue
        for stem in words & targets.keys():
            edges[rel].update(f for f in targets[stem] if f != rel)
    return edges


def _common_dir_depth(files: Sequence[str]) -> int:
    parents = [Path(f).parts[:-1] for f in files]
    depth = 0
    while all(len(p) > depth and p[depth] == parents[0][depth] for p in parents):
        depth += 1
    return depth


def _louvain_bins(files: list[str], edges: dict[str, set[str]]) -> list[list[str]]:
    g = nx.Graph()
    g.add_nodes_from(files)
    members = set(files)
    for src in files:
        for dst in edges.get(src, ()):
            if dst in members:
                g.add_edge(src, dst)
    communities = sorted((sorted(c) for c in louvain_communities(g, seed=0)), key=len, reverse=True)
    bins: list[list[str]] = []
    for comm in communities:  # first-fit: keep each community whole, cut only those bigger than a module
        for i in range(0, len(comm), MAX_MODULE_FILES):
            chunk = comm[i : i + MAX_MODULE_FILES]
            target = next((b for b in bins if len(b) + len(chunk) <= MAX_MODULE_FILES), None)
            if target is None:
                bins.append(list(chunk))
            else:
                target.extend(chunk)
    return bins


# Source-root folder names that say nothing about the business: always look below them for real packages.
GENERIC_ROOTS = {"main", "java", "kotlin", "scala", "src", "source", "sources", "lib", "webapp", "web-inf"}


def _split(name: str, files: list[str], edges: dict[str, set[str]], force: bool = False) -> dict[str, list[str]]:
    if len(files) <= MAX_MODULE_FILES and not force:
        return {name: files}
    depth = _common_dir_depth(files)
    children: dict[str, list[str]] = defaultdict(list)
    for f in files:
        parts = Path(f).parts
        children[parts[depth] if len(parts) - 1 > depth else ""].append(f)
    if len(children) == 1 and "" in children:  # flat folder: cut by references
        if force and depth:  # e.g. src/main/java/jp/co/acme/juchu/* -> "juchu", not "main"
            name = ident(Path(files[0]).parts[depth - 1])
        if len(files) <= MAX_MODULE_FILES:
            return {name: files}
        bins = _louvain_bins(files, edges)
        return {f"{name}_{i}": b for i, b in enumerate(bins, 1)} if len(bins) > 1 else {name: files}
    out: dict[str, list[str]] = {}
    for child, child_files in sorted(children.items()):
        # Under a generic root (src/main/java) the package name is the business name; under a real module
        # (an Odoo addon) the parent must stay in the name: "account_models", not a bare "models" that
        # collides across addons and turned into models_1 / models_2.
        child_name = f"{name}_core" if child == "" else ident(child) if force else ident(f"{name}_{child}")
        for sub_name, sub_files in _split(child_name, child_files, edges).items():
            key = sub_name if sub_name not in out else f"{name}_{sub_name}"
            out[key] = sub_files
    return out


def split_modules(
    root: Path, rel_paths: Sequence[str], base_module: Callable[[Path], str]
) -> tuple[dict[str, str], dict[str, set[str]]]:
    """Returns (file -> module, module -> modules it depends on)."""
    edges = reference_edges(root, rel_paths)
    groups: dict[str, list[str]] = defaultdict(list)
    for rel in rel_paths:
        groups[base_module(Path(rel))].append(rel)
    assignment: dict[str, str] = {}
    for base, files in groups.items():
        for module, module_files in _split(base, files, edges, force=base.lower() in GENERIC_ROOTS).items():
            key = module if module not in set(assignment.values()) or module == base else f"{base}_{module}"
            for f in module_files:
                assignment[f] = key
    deps: dict[str, set[str]] = defaultdict(set)
    for src, dsts in edges.items():
        for dst in dsts:
            a, b = assignment.get(src), assignment.get(dst)
            if a and b and a != b:
                deps[a].add(b)
    return assignment, deps


def build_order(modules: Sequence[str], deps: dict[str, set[str]]) -> list[str]:
    """Dependencies first. Cycles (A uses B, B uses A) stay together, in their original order."""
    g = nx.DiGraph()
    g.add_nodes_from(modules)
    g.add_edges_from((d, m) for m in modules for d in deps.get(m, ()) if d in g and d != m)
    cond = nx.condensation(g)
    index = {m: i for i, m in enumerate(modules)}
    order: list[str] = []
    for comp in nx.lexicographical_topological_sort(cond, key=lambda c: min(index[m] for m in cond.nodes[c]["members"])):
        order += sorted(cond.nodes[comp]["members"], key=index.get)
    return order


def dependency_cycles(modules: Sequence[str], deps: dict[str, set[str]]) -> list[list[str]]:
    """Return strongly connected components with >1 module (circular dependency groups)."""
    g = nx.DiGraph()
    g.add_nodes_from(modules)
    g.add_edges_from((d, m) for m in modules for d in deps.get(m, ()) if d in g and d != m)
    return sorted((sorted(c) for c in nx.strongly_connected_components(g) if len(c) > 1), key=lambda c: (len(c), c[0]))


def bounded_context_summary(modules: Sequence[str], deps: dict[str, set[str]]) -> dict[str, object]:
    """Classify modules into DAG-clean bounded contexts vs circular-dependency clusters."""
    cycles = dependency_cycles(modules, deps)
    cycle_peers: dict[str, list[str]] = {}
    for group in cycles:
        for mod in group:
            cycle_peers[mod] = [peer for peer in group if peer != mod]
    cyclic = set(cycle_peers)
    return {
        "cycle_groups": cycles,
        "cycle_peers": cycle_peers,
        "cyclic_modules": sorted(cyclic),
        "dag_clean_modules": [m for m in modules if m not in cyclic],
        "dag_clean": len(cycles) == 0,
    }
