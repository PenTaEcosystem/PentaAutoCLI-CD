"""
Universal Multi-Repo Migration Stage Planner & SCC Minimum-Cut Recommender.

Analyzes any repository's `specs/<project>/graph.json` + `contracts.json` (0% AI tokens)
and produces an actionable 3-stage modernization plan:
  - Stage 1: Truly runnable DAG-clean modules (all transitive deps outside SCCs), grouped in waves.
  - Stage 2: Ranked minimum-cut contract suggestions to shrink SCC clusters incrementally.
  - Stage 3: SCC-blocked entrypoints / framework modules & SQLGlot DDL tables for the App Shell.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

try:
    from engine.core.module_splitter import bounded_context_summary
    from engine.evals.harness_eval import STACK_SESSION_DIR
    from engine.spec_generator.rule_extractor import find_legacy_test_files
    from engine.spec_generator.spec_store import APPROVED, load_contracts, review_state
except ImportError:
    from core.module_splitter import bounded_context_summary
    from evals.harness_eval import STACK_SESSION_DIR
    from spec_generator.rule_extractor import find_legacy_test_files
    from spec_generator.spec_store import APPROVED, load_contracts, review_state


def _classify_language(files: list[str]) -> str:
    exts = Counter(Path(f.replace("\\", "/")).suffix.lower() for f in files)
    if not exts:
        return "other"
    if ".vue" in exts:
        return "vue"
    if any(e in exts for e in (".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", ".cjs")):
        return "js/ts"
    if ".rb" in exts:
        return "ruby"
    if ".py" in exts:
        return "python"
    if ".php" in exts:
        return "php"
    if ".go" in exts:
        return "go"
    if ".rs" in exts:
        return "rust"
    return next(iter(exts.keys())).lstrip(".") or "other"


def _merged_modules(project_dir: Path, stack: str) -> set[str]:
    sdir = project_dir / STACK_SESSION_DIR.get(stack, f"cli_sessions_{stack}")
    if not sdir.is_dir():
        sdir = project_dir / "cli_sessions"
    merged: set[str] = set()
    if not sdir.is_dir():
        return merged
    for sf in sdir.glob("cli_*.json"):
        try:
            data = json.loads(sf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("status") == "MERGED":
            mod = data.get("module") or sf.stem.removeprefix("cli_")
            if mod:
                merged.add(mod)
    return merged


def _transitive_deps(mod: str, deps_map: dict[str, set[str]]) -> set[str]:
    visited: set[str] = set()
    stack = list(deps_map.get(mod, ()))
    while stack:
        cur = stack.pop()
        if cur in visited:
            continue
        visited.add(cur)
        stack.extend(deps_map.get(cur, ()))
    return visited


def _topological_waves(mods: set[str], deps_map: dict[str, set[str]]) -> list[list[str]]:
    remaining = set(mods)
    done: set[str] = set()
    waves: list[list[str]] = []
    while remaining:
        ready = sorted(m for m in remaining if (deps_map.get(m, set()) & mods) <= done)
        if not ready:
            waves.append(sorted(remaining))
            break
        waves.append(ready)
        done.update(ready)
        remaining -= set(ready)
    return waves


def plan_stages(
    project_dir: Path,
    repo_dir: Path | None = None,
    stack: str = "typescript",
    top_cuts: int = 12,
) -> dict[str, Any]:
    """Build a 3-stage modernization plan from `graph.json` and `contracts.json`."""
    project_dir = project_dir.resolve()
    graph_file = project_dir / "graph.json"
    if not graph_file.exists():
        raise FileNotFoundError(f"Missing graph.json at {graph_file}")

    graph = json.loads(graph_file.read_text(encoding="utf-8"))
    raw_modules: dict[str, dict[str, Any]] = graph.get("modules", {})
    mod_names = sorted(raw_modules.keys())
    mod_set = set(mod_names)
    contracts = load_contracts(project_dir)
    merged = _merged_modules(project_dir, stack)
    modules_dir = project_dir / "modules"

    raw_deps = {m: set(raw_modules[m].get("dependencies", [])) & mod_set for m in mod_names}
    eff_deps = {m: raw_deps[m] - contracts.get(m, set()) for m in mod_names}
    bc = bounded_context_summary(mod_names, eff_deps)
    cyclic_set = set(bc["cyclic_modules"])

    # Partition DAG-clean modules into:
    # - Stage 1 (truly runnable now: no transitive dependency inside any SCC)
    # - Stage 3 (SCC-blocked clean modules: clean themselves, but depend on SCC modules)
    stage1_set: set[str] = set()
    stage3_blocked: list[dict[str, Any]] = []
    for m in bc["dag_clean_modules"]:
        trans = _transitive_deps(m, eff_deps)
        blocking_scc = sorted(trans & cyclic_set)
        if blocking_scc:
            files = raw_modules[m].get("files", [])
            stage3_blocked.append({
                "module": m,
                "lang": _classify_language(files),
                "files": len(files),
                "direct_scc_deps": sorted(eff_deps[m] & cyclic_set),
                "transitive_scc_count": len(blocking_scc),
                "merged": m in merged,
            })
        else:
            stage1_set.add(m)

    stage1_waves_raw = _topological_waves(stage1_set, eff_deps)
    stage1_waves: list[list[dict[str, Any]]] = []
    stage1_by_lang: Counter[str] = Counter()
    for wave in stage1_waves_raw:
        items = []
        for m in wave:
            files = raw_modules[m].get("files", [])
            lang = _classify_language(files)
            stage1_by_lang[lang] += 1
            ltests = find_legacy_test_files(repo_dir, files) if repo_dir and repo_dir.is_dir() else []
            items.append({
                "module": m,
                "lang": lang,
                "files": len(files),
                "deps": sorted(eff_deps[m]),
                "legacy_tests": len(ltests),
                "merged": m in merged,
            })
        stage1_waves.append(items)

    # Stage 2: Rank SCC minimum-cut candidates per cycle group
    scc_summaries: list[dict[str, Any]] = []
    cut_candidates: list[dict[str, Any]] = []
    for idx, group in enumerate(bc["cycle_groups"], 1):
        gset = set(group)
        langs = Counter(_classify_language(raw_modules[m].get("files", [])) for m in group)
        scc_summaries.append({
            "cycle": idx,
            "size": len(group),
            "languages": dict(langs),
            "sample": group[:5],
        })
        for m in group:
            in_scc_out = sorted(eff_deps[m] & gset)
            if not in_scc_out or len(in_scc_out) > 3:
                continue
            in_scc_in = sum(1 for other in gset if m in eff_deps[other])
            files = raw_modules[m].get("files", [])
            ltests = find_legacy_test_files(repo_dir, files) if repo_dir and repo_dir.is_dir() else []
            # Simulate cutting all in-SCC outgoing edges of `m`
            sim_deps = {k: (v - set(in_scc_out) if k == m else v) for k, v in eff_deps.items()}
            sim_bc = bounded_context_summary(mod_names, sim_deps)
            unlocked = sorted(cyclic_set - set(sim_bc["cyclic_modules"]))
            approved_providers = [p for p in in_scc_out if review_state(modules_dir, p) == APPROVED]
            cut_candidates.append({
                "cycle": idx,
                "consumer": m,
                "providers": in_scc_out,
                "edges_to_cut": len(in_scc_out),
                "unlocked_count": len(unlocked),
                "unlocked_modules": unlocked,
                "inbound_dependents": in_scc_in,
                "files": len(files),
                "lang": _classify_language(files),
                "legacy_tests": len(ltests),
                "approved_providers": approved_providers,
            })

    cut_candidates.sort(
        key=lambda c: (
            c["edges_to_cut"],
            -len(c["approved_providers"]),
            -c["unlocked_count"],
            -c["inbound_dependents"],
            -c["legacy_tests"],
            c["files"],
            c["consumer"],
        )
    )

    ddl_tables = sorted((graph.get("database") or {}).get("tables", {}).keys())
    stage1_done = sum(1 for m in stage1_set if m in merged)
    return {
        "project": project_dir.name,
        "stack": stack,
        "totals": {
            "modules": len(mod_names),
            "merged": len(merged),
            "stage1_runnable": len(stage1_set),
            "stage1_done": stage1_done,
            "stage1_remaining": len(stage1_set) - stage1_done,
            "stage2_cyclic": len(cyclic_set),
            "stage2_cycle_groups": len(bc["cycle_groups"]),
            "stage3_scc_blocked_clean": len(stage3_blocked),
            "active_contracts": sum(len(v) for v in contracts.values()),
            "ddl_tables": len(ddl_tables),
        },
        "stage_1": {
            "by_language": dict(stage1_by_lang),
            "waves": stage1_waves,
        },
        "stage_2": {
            "scc_groups": scc_summaries,
            "recommended_cuts": cut_candidates[:top_cuts],
        },
        "stage_3": {
            "scc_blocked_clean": sorted(stage3_blocked, key=lambda x: (x["transitive_scc_count"], x["module"])),
            "ddl_table_count": len(ddl_tables),
            "ddl_sample": ddl_tables[:15],
        },
    }


def format_stage_plan(plan: dict[str, Any]) -> str:
    t = plan["totals"]
    lines = [
        f"=== 3-STAGE MODERNIZATION PLAN: {plan['project']} [{plan['stack']}] ===",
        (
            f"Total: {t['modules']} modules | Merged: {t['merged']} | Active Contracts: {t['active_contracts']} | "
            f"DDL Tables: {t['ddl_tables']}"
        ),
        (
            f"  Stage 1 (Runnable DAG):   {t['stage1_runnable']} modules "
            f"({t['stage1_done']} merged, {t['stage1_remaining']} remaining) — {plan['stage_1']['by_language']}"
        ),
        f"  Stage 2 (SCC Cycles):     {t['stage2_cyclic']} modules across {t['stage2_cycle_groups']} cluster(s)",
        f"  Stage 3 (SCC-Blocked):    {t['stage3_scc_blocked_clean']} clean entrypoints/adapters waiting on SCCs",
        "",
        "Stage 1 Remaining Runnable Waves:",
    ]
    for w_idx, wave in enumerate(plan["stage_1"]["waves"], 1):
        todo = [x for x in wave if not x["merged"]]
        if not todo:
            continue
        preview = ", ".join(f"{x['module']}({x['lang']},{x['files']}f)" for x in todo[:8])
        more = f" +{len(todo) - 8} more" if len(todo) > 8 else ""
        lines.append(f"  Wave {w_idx} ({len(todo)} remaining): {preview}{more}")

    if plan["stage_2"]["recommended_cuts"]:
        lines.append("")
        lines.append("Stage 2 Top Minimum-Cut Contract Candidates:")
        for c in plan["stage_2"]["recommended_cuts"][:10]:
            provs = ", ".join(c["providers"])
            ready = " [contract-ready!]" if len(c["approved_providers"]) == len(c["providers"]) else ""
            lines.append(
                f"  - [SCC#{c['cycle']}] {c['consumer']} -> {provs} "
                f"(cut={c['edges_to_cut']}, unlocks={c['unlocked_count']}, in={c['inbound_dependents']}, "
                f"lang={c['lang']}, tests={c['legacy_tests']}){ready}"
            )

    if plan["stage_3"]["scc_blocked_clean"]:
        lines.append("")
        lines.append("Stage 3 SCC-Blocked Clean Modules (App Shell / Entrypoints):")
        for item in plan["stage_3"]["scc_blocked_clean"][:8]:
            lines.append(
                f"  - {item['module']} ({item['lang']}, {item['files']}f) "
                f"blocked by {item['transitive_scc_count']} SCC mod(s): {', '.join(item['direct_scc_deps'][:3])}"
            )
    return "\n".join(lines)
