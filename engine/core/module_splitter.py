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

import ast
import fnmatch
import json
import os
import re
import tomllib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path, PureWindowsPath
from typing import Any

import networkx as nx
from networkx.algorithms.community import louvain_communities

try:
    from engine.core.source_text import read_source
except ImportError:
    from core.source_text import read_source

MAX_MODULE_FILES = 40
# shortcut: a size-split cycle bigger than this stays blocked instead of merging (a Rails app/ whose layers all
# use each other would become one 2000-file module); slice such repos by domain (vertical slices) instead.
MAX_MERGE_FILES = 3 * MAX_MODULE_FILES
MAX_READ_BYTES = 500 * 1024
_WORD = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")


# Folders that hold no code to migrate: legacy tests (evidence, not modules), frontend assets, demo/perf data,
# translations, DB migrations, CI/dev tooling. Matched on any path segment, so addons/sale/tests/ and
# app/javascript/.../specs/ both count.
NON_MIGRATION_DIRS = {
    "tests": "tests", "test": "tests", "spec": "tests", "specs": "tests",
    "__tests__": "tests", "__mocks__": "tests", "fixtures": "tests", "factories": "tests",
    "static": "frontend assets",
    "populate": "demo/populate data", "demo": "demo/populate data",
    "test_data": "demo/populate data", "seeders": "demo/populate data",
    "i18n": "translations",
    "migrations": "db migrations", "migrate": "db migrations", "upgrades": "db migrations",
    "rubocop": "dev tooling", "docker": "dev tooling", "script": "dev tooling", "scripts": "dev tooling",
    ".github": "ci/tooling", ".circleci": "ci/tooling", "swagger": "docs/tooling", "docs": "docs/tooling",
}


def non_migration_reason(rel_path: str) -> str:
    """Why a file is not part of any migration module ('' when it is)."""
    p = Path(rel_path)
    for part in p.parts[:-1]:
        if part.lower() in NON_MIGRATION_DIRS:
            return NON_MIGRATION_DIRS[part.lower()]
    name = p.name
    # Test files outside a tests/ folder: foo.spec.js, foo.test.ts, foo_test.go, foo_spec.rb, test_foo.py.
    if _TEST_FILE.search(name):
        return "tests"
    if _STORY_FILE.search(name):
        return "stories/docs"
    if _TOOLING_CONFIG_FILE.search(name):
        return "dev tooling"
    return ""


_TEST_FILE = re.compile(r"(\.(spec|test)\.\w+|_(test|spec)\.\w+|^test_\w+\.py)$", re.IGNORECASE)
_STORY_FILE = re.compile(r"\.(story|stories)\.\w+$", re.IGNORECASE)
_TOOLING_CONFIG_FILE = re.compile(
    r"^(vitest\.|vite\.|jest\.|postcss\.|tailwind\.|histoire\.|workbox-config\.|\.eslintrc|"
    r"eslint\.config\.|prettier\.config\.|babel\.config\.|webpack\.|rollup\.)",
    re.IGNORECASE,
)

_LANG_FAMILIES = {
    ".rb": "ruby",
    ".js": "js", ".jsx": "js", ".ts": "js", ".tsx": "js", ".mjs": "js", ".cjs": "js", ".mts": "js", ".vue": "js",
    ".py": "python",
    ".java": "jvm", ".jsp": "jvm", ".kt": "jvm", ".scala": "jvm",
    ".cs": "dotnet", ".vb": "dotnet", ".bas": "dotnet", ".cls": "dotnet", ".frm": "dotnet", ".asp": "dotnet",
    ".php": "php",
    ".go": "go",
    ".rs": "rust",
    ".cbl": "cobol", ".cob": "cobol", ".cpy": "cobol",
    ".pas": "delphi", ".dpr": "delphi",
    ".sql": "sql", ".pls": "sql", ".pkb": "sql", ".pks": "sql",
}


def lang_family(path_str: str) -> str:
    """Coarse runtime/language family so name-based references never link e.g. Ruby files to Vue components."""
    suf = Path(path_str).suffix.lower()
    return _LANG_FAMILIES.get(suf, suf or "other")


def ident(name: str) -> str:
    """Module names become folders and Python import names: keep them identifiers."""
    s = re.sub(r"[^0-9A-Za-z_]+", "_", name).strip("_").lower() or "mod"
    return f"m_{s}" if s[0].isdigit() else s


_JS_SUFFIXES = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".vue")
_JS_IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)['"]([^'"\s]+)['"]""")


def _js_import_edges(
    root: Path, rel_paths: Sequence[str], packages: dict[str, tuple[str, list[str]]]
) -> dict[str, set[str]]:
    """file -> files it imports, for JS/TS/Vue: exact, where name guessing on `index`/`utils` files is noise.

    Relative specifiers resolve to files; a bare one naming a workspace package (`@acme/db`) links to that package.
    """
    by_posix = {r.replace("\\", "/"): r for r in rel_paths}
    pkg_dir = {name: d for d, (name, _) in packages.items()}
    pkg_first = {}
    # Bundler/tsconfig aliases ('dashboard/api/x', '@/components/x') point into some folder of the repo:
    # folder name -> the paths it sits under. shortcut: first match wins; read tsconfig paths if aliases collide.
    seg_prefixes: dict[str, list[str]] = defaultdict(list)
    for posix in sorted(by_posix):
        d = next((d for d in pkg_dir.values() if posix.startswith(d + "/")), None)
        if d:
            pkg_first.setdefault(d, posix)
        parts = posix.split("/")[:-1]
        for i, seg in enumerate(parts):
            prefix = "/".join(parts[:i])
            if prefix not in seg_prefixes[seg]:
                seg_prefixes[seg].append(prefix)

    def resolve(base: str) -> str | None:
        for cand in (base, *(base + s for s in _JS_SUFFIXES), *(f"{base}/index{s}" for s in _JS_SUFFIXES)):
            if cand in by_posix:
                return by_posix[cand]
        return None

    edges: dict[str, set[str]] = defaultdict(set)
    for posix, rel in by_posix.items():
        if not posix.endswith(_JS_SUFFIXES):
            continue
        try:
            text = read_source(root / rel)
        except OSError:
            continue
        for spec in _JS_IMPORT.findall(text):
            if spec.startswith("."):
                hit = resolve(os.path.normpath(os.path.join(os.path.dirname(posix), spec)).replace("\\", "/"))
            else:
                parts = spec.split("/")
                name = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
                d = pkg_dir.get(name)
                sub = "/".join(parts[2:] if spec.startswith("@") else parts[1:])
                hit = d and (resolve(f"{d}/{sub}" if sub else f"{d}/src/index") or resolve(f"{d}/index")
                             or by_posix.get(pkg_first.get(d, "")))
                if not d:  # not a workspace package: an alias into the repo, or an npm dependency (no hit)
                    alias = spec[2:] if spec[:2] in ("@/", "~/") else spec
                    head = alias.split("/")[0]
                    hit = next((h for p in seg_prefixes.get(head, ()) if (h := resolve(f"{p}/{alias}" if p else alias))),
                               None)
            if hit and hit != rel:
                edges[rel].add(hit)
    return edges


_GENERIC_STEMS = {
    "index", "config", "application", "base", "helper", "helpers", "utils", "util", "types", "type",
    "constants", "routes", "schema", "seeds", "version", "client", "server", "error", "errors",
    "main", "core", "common", "shared", "default", "setup", "data", "item", "list", "form", "view", "page",
}


def reference_edges(
    root: Path, rel_paths: Sequence[str], packages: dict[str, tuple[str, list[str]]] | None = None
) -> dict[str, set[str]]:
    """file -> files it references. JS/TS/Vue files: their imports. Other languages (no reliable import to follow:
    Ruby autoload, COBOL copybooks, Java packages...): the names they mention that another file's stem defines
    within the SAME language family (or SQL). Ambiguous/generic names are ignored."""
    edges = _js_import_edges(root, rel_paths, packages or {})
    by_fam_stem: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for rel in rel_paths:
        fam = lang_family(rel)
        stem = Path(rel).stem
        if stem.lower() in _GENERIC_STEMS:
            continue
        # Code names what snake/kebab-case files define in CamelCase: conversation_service.rb -> ConversationService,
        # chat-list.vue -> ChatList. A stem that is not an identifier ("chat-list") can only be found that way.
        camel = "".join(p[:1].upper() + p[1:] for p in re.split(r"[_\-.]+", stem) if p)
        for name in {stem, camel} if ("_" in stem or "-" in stem) else {stem}:
            if len(name) >= 4 and name.lower() not in _GENERIC_STEMS:
                by_fam_stem[fam][name].append(rel)
    targets_by_fam = {
        fam: {stem: files for stem, files in stems.items() if len(files) <= 3}
        for fam, stems in by_fam_stem.items()
    }
    for rel in rel_paths:
        if rel.endswith(_JS_SUFFIXES):
            continue
        fam = lang_family(rel)
        candidates = dict(targets_by_fam.get(fam, {}))
        if fam != "sql" and "sql" in targets_by_fam:
            for k, v in targets_by_fam["sql"].items():
                candidates.setdefault(k, v)
        if not candidates:
            continue
        path = root / rel
        try:
            if path.stat().st_size > MAX_READ_BYTES:
                continue
            words = set(_WORD.findall(read_source(path)))
        except OSError:
            continue
        for stem in words & candidates.keys():
            edges[rel].update(f for f in candidates[stem] if f != rel)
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

# Technical layers of MVC/service-style apps (Rails, Django, Laravel, Spring, Vue/React). A folder whose children are
# layers is cut by business domain across them (models/conversation.rb + controllers/.../conversations_controller.rb
# + services/conversations/* = "conversation"): cutting it per layer gives modules that all use each other.
LAYER_DIRS = {
    "models", "controllers", "services", "views", "helpers", "jobs", "mailers", "policies", "serializers", "presenters",
    "decorators", "finders", "builders", "listeners", "workers", "channels", "actions", "forms", "queries", "validators",
    "repositories", "entities", "handlers", "dispatchers", "mailboxes", "store", "stores", "components",
    "components-next", "pages", "routes", "api", "composables", "hooks", "mixins", "helper", "domain", "usecases",
}
MIN_LAYER_DIRS = 3
# Folder levels that only namespace code (api/v1/accounts/...), never name a business domain.
_NAMESPACE_DIRS = {"api", "v1", "v2", "v3", "v4", "admin", "super_admin", "public", "platform", "internal", "accounts",
                   "concerns", "shared", "base", "common", "core", "modules", "dashboard", "app", "src", "lib",
                   "enterprise", "ee"}  # enterprise/ee: overlay folders (GitLab, Chatwoot) that mirror the app's domains
# Words that say what a file is technically, not which domain it belongs to.
_TECH_WORDS = {"controller", "controllers", "service", "services", "job", "jobs", "mailer", "policy", "serializer",
               "helper", "helpers", "finder", "builder", "listener", "presenter", "decorator", "worker", "channel",
               "action", "actions", "form", "query", "validator", "repository", "entity", "handler", "store", "component",
               "page", "view", "model", "concern", "api", "index", "base", "application", "main", "types", "type", "utils",
               "util", "constants", "mixin", "new", "edit", "show", "list", "item", "create", "update", "delete"}


def domain_of(below_layer: Sequence[str]) -> str:
    """Business domain of a file from its path below the layer folder: the first non-namespace folder, else the file
    name, without technical words, singular. ('api','v1','conversations','messages_controller.rb') -> 'conversation'."""
    dirs, stem = below_layer[:-1], Path(below_layer[-1]).stem
    for cand in [d for d in dirs if d.lower() not in _NAMESPACE_DIRS] + [stem]:
        words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", cand).lower().replace("-", "_").split("_")
        words = [w for w in words if w and w not in _TECH_WORDS and not w.isdigit()]
        if words:
            w = words[0]
            if w.endswith("ies") and len(w) > 4:
                return w[:-3] + "y"
            if w.endswith(("xes", "ches", "shes", "sses", "zes")):
                return w[:-2]
            return w[:-1] if w.endswith("s") and not w.endswith("ss") and len(w) > 3 else w
    return "core"


def _domain_slices(name: str, files: list[str], depth: int, edges: dict[str, set[str]]) -> dict[str, list[str]]:
    """Cut files that sit in layer folders (at path index `depth`) into modules by business domain: domains that use
    each other most share a module (Louvain on the domain graph), each module at most MAX_MODULE_FILES files."""
    by_domain: dict[str, list[str]] = defaultdict(list)
    for f in files:
        by_domain[domain_of(Path(f).parts[depth + 1:])].append(f)
    dom = {f: d for d, fs in by_domain.items() for f in fs}
    g = nx.Graph()
    g.add_nodes_from(by_domain)
    for f in files:
        for dst in edges.get(f, ()):
            if dst in dom and dom[dst] != dom[f]:
                w = g.get_edge_data(dom[f], dom[dst], {"weight": 0})["weight"]
                g.add_edge(dom[f], dom[dst], weight=w + 1)
    out: dict[str, list[str]] = {}
    for comm in sorted((sorted(c) for c in louvain_communities(g, weight="weight", seed=0)), key=len, reverse=True):
        bins: list[list[str]] = []  # first-fit, domains kept whole, biggest first so it names its module
        for d in sorted(comm, key=lambda d: (-len(by_domain[d]), d)):
            if len(by_domain[d]) > MAX_MODULE_FILES:
                for i, part in enumerate(_louvain_bins(by_domain[d], edges), 1):
                    out[ident(f"{name}_{d}_{i}")] = part
                continue
            target = next((b for b in bins if len(b) + len(by_domain[d]) <= MAX_MODULE_FILES), None)
            if target is None:
                bins.append(list(by_domain[d]))
                out[ident(f"{name}_{d}")] = bins[-1]
            else:
                target.extend(by_domain[d])
    return out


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
    layers = [c for c in children if c.lower() in LAYER_DIRS]
    if len(layers) >= MIN_LAYER_DIRS:  # MVC-style tree: slice the layers by domain, recurse into the rest
        out = _domain_slices(name, [f for c in layers for f in children[c]], depth, edges)
        children = {c: fs for c, fs in children.items() if c not in layers}
    else:
        out = {}
    for child, child_files in sorted(children.items()):
        # Under a generic root (src/main/java) the package name is the business name; under a real module
        # (an Odoo addon) the parent must stay in the name: "account_models", not a bare "models" that
        # collides across addons and turned into models_1 / models_2. Avoid doubling identical prefixes (config_config).
        child_id = ident(child)
        if child == "":
            child_name = f"{name}_core"
        elif force or child_id == name or child_id.startswith(f"{name}_"):
            child_name = child_id
        else:
            child_name = ident(f"{name}_{child}")
        for sub_name, sub_files in _split(child_name, child_files, edges).items():
            key = sub_name if sub_name not in out else f"{name}_{sub_name}"
            out[key] = sub_files
    return out


def split_modules(
    root: Path, rel_paths: Sequence[str], base_module: Callable[[Path], str],
    packages: dict[str, tuple[str, list[str]]] | None = None,
) -> tuple[dict[str, str], dict[str, Counter]]:
    """Returns (file -> module, module -> {module it depends on: number of file references behind that edge})."""
    edges = reference_edges(root, rel_paths, packages)
    groups: dict[str, list[str]] = defaultdict(list)
    for rel in rel_paths:
        groups[base_module(Path(rel))].append(rel)
    assignment: dict[str, str] = {}
    for base, files in groups.items():
        for module, module_files in _split(base, files, edges, force=base.lower() in GENERIC_ROOTS).items():
            key = module if module not in set(assignment.values()) or module == base else f"{base}_{module}"
            for f in module_files:
                assignment[f] = key
    deps: dict[str, Counter] = defaultdict(Counter)
    for src, dsts in edges.items():
        for dst in dsts:
            a, b = assignment.get(src), assignment.get(dst)
            if a and b and a != b:
                deps[a][b] += 1
    return assignment, deps


def suggest_cuts(deps: dict[str, set[str]], refs: dict[tuple[str, str], int]) -> list[dict[str, Any]]:
    """For every dependency cycle, a small set of edges whose removal leaves a DAG, cheapest first.

    Each cut is where an engineer extracts an interface (the caller keeps only a contract of the callee) or moves the
    shared code. Weighted greedy feedback-arc-set (Eades et al.): order modules sources-first, cut the edges that point
    backwards; `refs` (file references behind an edge) makes heavily used edges the last to be cut.
    """
    cuts: list[dict[str, Any]] = []
    for i, group in enumerate(dependency_cycles(sorted(deps), deps), 1):
        alive = set(group)
        out = {u: {v: refs.get((u, v), 1) for v in deps[u] if v in alive and v != u} for u in group}
        inn: dict[str, dict[str, int]] = defaultdict(dict)
        for u, vs in out.items():
            for v, w in vs.items():
                inn[v][u] = w
        head, tail = [], []
        while alive:
            changed = True
            while changed:
                changed = False
                for u in sorted(alive):
                    if not any(v in alive for v in out[u]):
                        tail.append(u)
                    elif not any(v in alive for v in inn[u]):
                        head.append(u)
                    else:
                        continue
                    alive.discard(u)
                    changed = True
            if alive:
                u = max(sorted(alive), key=lambda n: sum(w for v, w in out[n].items() if v in alive)
                        - sum(w for v, w in inn[n].items() if v in alive))
                head.append(u)
                alive.discard(u)
        # Dependencies before dependents: an edge u -> v (u uses v) must point to an earlier module.
        pos = {n: k for k, n in enumerate(tail + head[::-1])}
        group_cuts = [{"cycle": i, "from": u, "to": v, "refs": w} for u in group for v, w in out[u].items()
                      if pos[v] > pos[u]]
        cuts += sorted(group_cuts, key=lambda c: (c["refs"], c["from"], c["to"]))
    return cuts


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


def manifest_depends(path: Path) -> list[str]:
    """`depends` of an Odoo __manifest__.py ([] when unreadable)."""
    try:
        return list(ast.literal_eval(path.read_text(encoding="utf-8")).get("depends", []))
    except (ValueError, SyntaxError, OSError, AttributeError, TypeError, MemoryError, RecursionError):
        return []


# One reader per ecosystem: manifest path -> (package name, names of the packages it declares as dependencies).
def _keys(data: dict, *sections: str) -> list[str]:
    return [k for s in sections for k in (data.get(s) or {})]


def _npm(p: Path) -> tuple[str, list[str]]:
    data = json.loads(read_source(p))
    return data.get("name") or p.parent.name, _keys(data, "dependencies", "devDependencies", "peerDependencies",
                                                    "optionalDependencies")


def _composer(p: Path) -> tuple[str, list[str]]:
    data = json.loads(read_source(p))
    return data.get("name") or p.parent.name, _keys(data, "require", "require-dev")


def _maven(p: Path) -> tuple[str, list[str]]:
    text = re.sub(r"<parent>.*?</parent>", "", read_source(p), flags=re.DOTALL)  # the parent's artifactId is not ours
    name = re.search(r"<artifactId>\s*([^<\s]+)", text)
    deps = re.findall(r"<dependency>.*?<artifactId>\s*([^<\s]+)", text, flags=re.DOTALL)
    return (name.group(1) if name else p.parent.name), deps


def _gradle(p: Path) -> tuple[str, list[str]]:
    refs = re.findall(r"project\(\s*(?:path\s*[:=]\s*)?['\"]([^'\"]+)['\"]", read_source(p))
    return p.parent.name, [r.rsplit(":", 1)[-1] for r in refs]


def _gomod(p: Path) -> tuple[str, list[str]]:
    text = read_source(p)
    name = re.search(r"^module\s+(\S+)", text, flags=re.MULTILINE)
    deps = re.findall(r"^\s*(?:require\s+)?([\w.\-]+(?:/[\w.\-~]+)+)\s+v\S+", text, flags=re.MULTILINE)
    return (name.group(1) if name else p.parent.name), deps


def _cargo(p: Path) -> tuple[str, list[str]]:
    data = tomllib.loads(read_source(p))
    return data.get("package", {}).get("name", p.parent.name), _keys(data, "dependencies", "dev-dependencies",
                                                                     "build-dependencies")


def _pyproject(p: Path) -> tuple[str, list[str]]:
    project = tomllib.loads(read_source(p)).get("project", {})
    deps = [m.group(0) for d in project.get("dependencies", []) if (m := re.match(r"[A-Za-z0-9_.\-]+", d))]
    return project.get("name", p.parent.name), deps


def _csproj(p: Path) -> tuple[str, list[str]]:
    refs = re.findall(r"<ProjectReference\s+Include=\"([^\"]+)\"", read_source(p))
    return p.stem, [PureWindowsPath(r).stem for r in refs]


def _gemspec(p: Path) -> tuple[str, list[str]]:
    text = read_source(p)
    name = re.search(r"\.name\s*=\s*['\"]([^'\"]+)", text)
    deps = re.findall(r"add_(?:runtime_|development_)?dependency\s*\(?\s*['\"]([^'\"]+)", text)
    return (name.group(1) if name else p.stem), deps


def _odoo(p: Path) -> tuple[str, list[str]]:
    return p.parent.name, manifest_depends(p)


# Checked in this order when one folder has several manifests.
MANIFEST_READERS: list[tuple[str, Callable[[Path], tuple[str, list[str]]]]] = [
    ("__manifest__.py", _odoo), ("pom.xml", _maven), ("build.gradle.kts", _gradle), ("build.gradle", _gradle),
    ("Cargo.toml", _cargo), ("go.mod", _gomod), ("*.csproj", _csproj), ("*.gemspec", _gemspec),
    ("composer.json", _composer), ("pyproject.toml", _pyproject), ("package.json", _npm),
]


def find_packages(root: Path, skip_dirs: Iterable[str] = ()) -> dict[str, tuple[str, list[str]]]:
    """package folder (relative posix path, never the repo root) -> (name, declared dependency names).

    A package is any folder with a build manifest: Odoo addon, Maven/Gradle module, Cargo crate, Go module,
    .NET project, gem, Composer/npm/Python package. A root-level manifest says nothing about how to split the repo.
    """
    skip = set(skip_dirs)
    found: dict[str, tuple[str, list[str]]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".") and d.lower() not in NON_MIGRATION_DIRS]
        here = Path(dirpath)
        rel = here.relative_to(root).as_posix()
        if rel == ".":
            continue
        for pattern, reader in MANIFEST_READERS:
            hit = next((f for f in filenames if fnmatch.fnmatch(f, pattern)), None)
            if hit is None:
                continue
            try:
                name, deps = reader(here / hit)
            except (OSError, ValueError, SyntaxError, AttributeError, TypeError):  # tomllib/json errors are ValueError
                continue
            found[rel] = (str(name), [str(d) for d in deps])
            break
    return found


def _odoo_models(path: Path) -> tuple[set[str], set[str]]:
    """(models this file defines with `_name`, models it extends with `_inherit`)."""
    try:
        tree = ast.parse(read_source(path))
    except (OSError, SyntaxError, ValueError, MemoryError, RecursionError):
        return set(), set()
    defined, extended = set(), set()
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        attrs: dict[str, set[str]] = {}
        for stmt in cls.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                v = stmt.value
                items = v.elts if isinstance(v, (ast.List, ast.Tuple)) else [v]
                attrs[stmt.targets[0].id] = {e.value for e in items if isinstance(e, ast.Constant) and isinstance(e.value, str)}
        inherit = attrs.get("_inherit", set())
        defined |= attrs.get("_name", set()) - inherit
        extended |= inherit
    return defined, extended


def known_unit_deps(
    root: Path, files_by_unit: dict[str, Sequence[str]], packages: dict[str, tuple[str, list[str]]]
) -> dict[str, set[str]]:
    """unit (= ident of a package name, see find_packages) -> every unit it provably depends on, transitively.

    Proof comes from the declared dependencies of each package manifest, even when the chain runs through packages
    missing from the repo, and for Odoo also from model inheritance: extending a model (`_inherit = 'account.move'`)
    needs the addon that defines it. Build tools refuse cyclic declarations, so this is a partial order.
    """
    direct: dict[str, set[str]] = defaultdict(set)
    odoo_units = set()
    for rel_dir, (name, deps) in packages.items():
        direct[ident(name)] |= {ident(d) for d in deps}
        if (root / rel_dir / "__manifest__.py").exists():
            odoo_units.add(ident(name))
    definer: dict[str, str] = {}
    extends: dict[str, set[str]] = defaultdict(set)
    for unit in odoo_units:
        for rel in files_by_unit.get(unit, ()):
            if rel.endswith(".py"):
                defined, extended = _odoo_models(root / rel)
                definer.update(dict.fromkeys(defined, unit))
                extends[unit] |= extended
    for unit, models in extends.items():
        direct[unit] |= {definer[m] for m in models if m in definer and definer[m] != unit}
    closure: dict[str, set[str]] = {}
    for unit, depends in direct.items():
        seen, stack = set(), list(depends)
        while stack:
            dep = stack.pop()
            if dep not in seen:
                seen.add(dep)
                stack.extend(direct.get(dep, ()))
        closure[unit] = seen
    return closure


def resolve_false_cycles(
    deps: dict[str, set[str]], unit_of: dict[str, str], known: dict[str, set[str]], sizes: dict[str, int]
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Remove the dependency cycles the scanner itself made up. Edits `deps` in place.

    1. Between two units with a manifest (`known`, from known_unit_deps), keep an edge only when the manifest /
       _inherit chain proves it. Name-based references ("account mentions `product`") point the wrong way and glue
       a whole ERP into one cycle; between addons the real links are manifests, inheritance and imports.
       Units without a manifest (Java packages, plain folders) keep every edge.
    2. A cycle whose modules all come from one real unit (an addon cut into account_models_1/_2 for size) was created
       by our own split: merge it back. Generic roots (src/, java/) are excluded: their packages are real modules
       whose cycles an engineer must break. So are cycles over MAX_MERGE_FILES files (`sizes`: module -> files).
    Returns (module -> merged module name, dropped edges with their reason).
    """
    dropped = []
    for mod, targets in deps.items():
        src = unit_of.get(mod)
        for dst_mod in sorted(targets):
            dst = unit_of.get(dst_mod)
            if not (src and dst and src != dst and src in known) or dst in known[src]:
                continue
            if dst in known:
                why = "would close a cycle" if src in known[dst] else "no manifest / _inherit proof"
            else:  # a package can only declare packages, never a loose folder (repo scripts, config/, dev/)
                why = "a package cannot depend on a folder without a manifest"
            targets.discard(dst_mod)
            dropped.append({"from": mod, "to": dst_mod, "reason": f"'{src}' -> '{dst}': {why}"})

    # Each cycle becomes its own module: merging one strongly connected component never creates a new cycle,
    # merging two of them into one name can.
    merged: dict[str, str] = {}
    taken = set(unit_of)
    for group in dependency_cycles(sorted(unit_of), deps):
        units = {unit_of[m] for m in group}
        if (len(units) != 1 or next(iter(units)).lower() in GENERIC_ROOTS
                or sum(sizes.get(m, 0) for m in group) > MAX_MERGE_FILES):
            continue
        unit = next(iter(units))
        name = next(n for n in (unit, f"{unit}_merged", *(f"{unit}_merged_{i}" for i in range(2, 99)))
                    if n in group or n not in taken)
        taken.add(name)
        merged.update({m: name for m in group})
    return merged, dropped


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
