"""
Pipeline Runner: Human-in-the-Loop Spec-Driven Module Modernization Orchestrator.
Consolidated directory structure:
- repos/<project>/                 (Source repositories)
- specs/constitution.md            (Global SDD Constitution)
- specs/<project>/graph.json       (AST & SQLGlot dependency graph + Bounded-Context DAG analysis)
- specs/<project>/slices/          (Repomix XML context slices)
- specs/<project>/modules/         (Module-level SDD specifications & chunk checkpoints)
- specs/<project>/cli_sessions/    (Per-CLI reasoning, steps, command & generated files)
- specs/<project>/output/<project>_<stack>/  (generated codebase, one git repo per target language;
                                              deleting specs/<project>/ removes the whole project)
"""

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from engine.core.graph_builder import GraphBuilder
from engine.core.module_splitter import bounded_context_summary, build_order
from engine.hooks.acceptance import ACCEPTANCE_STACKS, run_suite, write_suite
from engine.hooks.pre_ci_gate import GateStatus, PreCIGateRunner
from engine.pipeline.module_builder import GATE_STACKS, build_module, force_rmtree, git
from engine.slicer.repomix_slicer import RepomixSlicer
from engine.spec_generator.board import latest_session, running_path
from engine.spec_generator.rule_extractor import (
    RULES_SCHEMA,
    extract_rules,
    verify_source,
)
from engine.spec_generator.spec_store import (
    APPROVED,
    acceptance_cases,
    brief_sha256,
    build_facts,
    contract_text,
    load_contracts,
    load_spec,
    refresh_spec,
    review_state,
    save_spec,
    spec_json_path,
    write_brief,
)

# agy model (`agy models` lists them); override with PENTA_AGY_MODEL, e.g. gemini-4-hydrogen-xhigh.
AGENT_MODEL = os.environ.get("PENTA_AGY_MODEL", "gemini-4-hydrogen-xhigh")
# Claude Opus 5.5 with high effort by default; escalates to xhigh on retry attempts (pstack-models).
CLAUDE_MODEL = os.environ.get("PENTA_CLAUDE_MODEL", "opus")
CLAUDE_EFFORT = os.environ.get("PENTA_CLAUDE_EFFORT", "high")
CLAUDE_RETRY_EFFORT = os.environ.get("PENTA_CLAUDE_RETRY_EFFORT", "xhigh")


def find_claude_cmd() -> list[str] | None:
    """Claude Code CLI command, or None when it is not installed.

    A Windows npm `claude.cmd` shim runs through cmd.exe, which cuts multi-line prompts at the first
    newline, so for npm installs run the package's cli.js with node directly.
    """
    native = [Path.home() / ".local" / "bin" / "claude.exe", Path.home() / ".local" / "bin" / "claude"]
    exe = shutil.which("claude.exe") or next((str(p) for p in native if p.is_file()), None)
    if exe:
        return [exe]
    found = shutil.which("claude")
    if found and not found.lower().endswith((".cmd", ".bat")):
        return [found]
    cli_js = Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
    node = shutil.which("node")
    if node and cli_js.is_file():
        return [node, str(cli_js)]
    return None


def find_agy_cli() -> str:
    """Find agy CLI binary for Google Pro subscription across Windows, macOS, and Linux."""
    which_agy = shutil.which("agy")
    if which_agy:
        return which_agy
    candidates = [
        Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.EXE",
        Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe",
        Path.home() / ".local" / "bin" / "agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ]
    for p in candidates:
        if p.exists() and (os.name == "nt" or os.access(p, os.X_OK)):
            return str(p)
    return "agy"


def _repo_scan_fingerprint(repo_dir: Path) -> str:
    """Fast fingerprint of a source repository so unchanged repos skip redundant Stage 1 AST rescans."""
    if (repo_dir / ".git").exists():
        try:
            head = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            status = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if head.returncode == 0 and status.returncode == 0:
                h = hashlib.sha256()
                h.update(head.stdout.strip().encode("utf-8"))
                h.update(b"\n")
                h.update(status.stdout.encode("utf-8"))
                return f"git:{h.hexdigest()[:24]}"
        except (OSError, subprocess.SubprocessError):
            pass
    h = hashlib.sha256()
    count = 0
    for p in sorted(repo_dir.rglob("*")):
        if p.is_file() and ".git" not in p.parts:
            st = p.stat()
            h.update(f"{p.relative_to(repo_dir).as_posix()}:{st.st_size}:{st.st_mtime_ns}\n".encode())
            count += 1
    return f"fs:{count}:{h.hexdigest()[:24]}"


def _parse_target_modules(target_module: str | None) -> list[str]:
    """Parse single or comma-separated `--module a,b,c` selector into normalized module names."""
    if not target_module:
        return []
    out: list[str] = []
    for part in target_module.split(","):
        cleaned = part.strip().lower()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def parse_spec_metadata(spec_text: str, mod_info: dict[str, Any] | None = None) -> dict[str, Any]:
    """Parse domain fields, business rules, and functions from a Spec Markdown file."""
    mod_info = mod_info or {}
    domain_fields = []
    business_rules = []
    custom_functions = []

    for line in spec_text.splitlines():
        line_s = line.strip()
        if line_s.startswith("- `") and "`:" in line_s:
            f = line_s.split("`")[1]
            if f and f not in domain_fields:
                domain_fields.append(f)
        elif line_s.startswith(("- **RULE-", "- RULE-", "1. **RULE-")):
            clean_rule = re.sub(r"^[-0-9\.\s\*]+", "", line_s).strip("* ")
            if clean_rule:
                business_rules.append(clean_rule)
        elif line_s.startswith(("- Hàm `", "- Function `")) or "Hàm `" in line_s:
            m = re.search(r"`([a-zA-Z0-9_]+)\(\)`", line_s)
            if m and m.group(1) not in custom_functions:
                custom_functions.append(m.group(1))

    if not domain_fields:
        domain_fields = mod_info.get("fields", ["id", "name", "status"])
    if not business_rules:
        business_rules = [
            "RULE-01: Kiểm tra tính hợp lệ bắt buộc của trường dữ liệu chính.",
            "RULE-02: Bảo toàn và hiện đại hóa các hàm nghiệp vụ cốt lõi từ mã nguồn gốc."
        ]
    if not custom_functions:
        custom_functions = mod_info.get("functions", [])

    return {
        "domain_fields": domain_fields,
        "business_rules": business_rules,
        "custom_functions": custom_functions,
        "is_customized": "USER_CUSTOMIZED_SPEC: true" in spec_text
    }


class AsyncPipelineRunner:
    def __init__(self, workspace_root: Path):
        self.workspace = workspace_root
        self.repos_dir = self.workspace / "repos"
        self.specs_dir = self.workspace / "specs"
        self.outputs_dir = self.workspace / "outputs"
        self.agy_cli = find_agy_cli()
        # Coding agents in priority order: agy (Gemini 4 Hydrogen XHigh) first, Claude Code (Opus 5.5) as fallback.
        # Each entry is the command before "-p <prompt>"; tests swap this list for a fake agent.
        # Both get file-write permissions only; the Pre-CI gate runs the tests, not the agent.
        claude = find_claude_cmd()
        self.agents: list[tuple[str, list[str]]] = [
            # accept-edits: file writes only (verified with agy 1.5.13); the gate runs the tests, not the agent.
            ("agy", [self.agy_cli, "--mode", "accept-edits", "--model", AGENT_MODEL]),
            *([("claude", [*claude, "--permission-mode", "acceptEdits", "--strict-mcp-config",
                           "--tools", "Read,Write,Edit,Glob,Grep",
                           "--model", CLAUDE_MODEL, "--effort", CLAUDE_EFFORT])] if claude else []),
        ]
        # Stage 3 rule extraction: read-only answer, no tools or MCP servers at all.
        self.rule_extractors = [
            # plan = read-only; --output-format json wraps clean response text; print-timeout guards runaway turns.
            ("agy", [self.agy_cli, "--mode", "plan", "--print-timeout", "300s", "--output-format", "json", "--model", AGENT_MODEL, "-p"], False),
            *([("claude", [*claude, "-p", "--tools", "", "--strict-mcp-config", "--output-format", "json",
                           "--json-schema", json.dumps(RULES_SCHEMA),
                           "--model", CLAUDE_MODEL, "--effort", CLAUDE_EFFORT], True)] if claude else []),
        ]

        # Ensure only the 3 clean data directories exist
        for d in [self.repos_dir, self.specs_dir, self.outputs_dir]:
            d.mkdir(parents=True, exist_ok=True)

    async def run(
        self,
        repo_source: str,
        project_name: str | None = None,
        event_queue: asyncio.Queue | None = None,
        use_cached_cli_if_available: bool = False,
        target_stack: str = "laravel",
        custom_instructions: str = "",
        target_module: str | None = None,
        max_modules: int = 15,
        force_rescan: bool = False,
        max_parallel: int = 3,
    ) -> dict[str, Any]:
        """
        Execute end-to-end pipeline with real-time SSE event publishing and Multi-CLI session tracking.
        Supports dynamic Target Stacks: 'laravel', 'python', 'typescript', 'refactor'.
        Supports Incremental / Modular updates via target_module (chỉ chạy lại module cần sửa).
        """
        live_log_file: Path | None = None

        async def emit(channel: str, text: str, data: dict[str, Any] | None = None):
            payload = {
                "ts": datetime.now(UTC).isoformat(),
                "channel": channel,
                "text": text,
                "data": data or {},
            }
            if event_queue:
                await event_queue.put(payload)
            if live_log_file is not None and channel in ("stage", "system", "speckit", "pytest", "cli_reasoning", "cli_block"):
                try:
                    compact_data = {
                        k: v for k, v in (data or {}).items()
                        if k in ("stage_index", "status", "percent", "module", "line", "cli_id", "title")
                    }
                    entry = {"ts": payload["ts"], "channel": channel, "text": text[:500], "data": compact_data}
                    with live_log_file.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                except OSError:
                    pass

        # Normalize target stack
        target_stack = (target_stack or "laravel").strip().lower()

        # Normalize project_name and output clone name
        clean_source = repo_source.strip()
        if not project_name:
            if clean_source.endswith(".git"):
                project_name = clean_source.rstrip("/").split("/")[-1].replace(".git", "").lower()
            elif "/" in clean_source:
                project_name = clean_source.rstrip("/").split("/")[-1].lower()
            else:
                project_name = clean_source.lower() or "pentamarket"

        # Strip suffixes
        base_project = re.sub(r"(_clone|_laravel|_ts|_rust|_go|_golang|_fastapi|_spring|_dotnet|_refactored)$", "", project_name.strip().lower())
        base_project = re.sub(r"[^a-z0-9_-]", "_", base_project) or "pentamarket"

        if target_stack == "laravel":
            clone_folder_name = f"{base_project}_laravel"
            cli_subfolder = "cli_sessions_laravel"
            stack_label = "Laravel 11 REST API"
        elif target_stack == "rust":
            clone_folder_name = f"{base_project}_rust"
            cli_subfolder = "cli_sessions_rust"
            stack_label = "Rust Axum & Tokio"
        elif target_stack == "golang":
            clone_folder_name = f"{base_project}_go"
            cli_subfolder = "cli_sessions_golang"
            stack_label = "Golang Clean Architecture"
        elif target_stack == "fastapi":
            clone_folder_name = f"{base_project}_fastapi"
            cli_subfolder = "cli_sessions_fastapi"
            stack_label = "Python FastAPI"
        elif target_stack == "spring":
            clone_folder_name = f"{base_project}_spring"
            cli_subfolder = "cli_sessions_spring"
            stack_label = "Spring Boot 3"
        elif target_stack == "dotnet":
            clone_folder_name = f"{base_project}_dotnet"
            cli_subfolder = "cli_sessions_dotnet"
            stack_label = ".NET 8 Web API"
        elif target_stack == "typescript":
            clone_folder_name = f"{base_project}_ts"
            cli_subfolder = "cli_sessions_ts"
            stack_label = "TypeScript (Node / Clean Architecture)"
        elif target_stack == "refactor":
            clone_folder_name = f"{base_project}_refactored"
            cli_subfolder = "cli_sessions_refactor"
            stack_label = "In-Place Refactoring"
        else:
            clone_folder_name = f"{base_project}_clone"
            cli_subfolder = "cli_sessions"
            stack_label = "Python Clean Architecture"

        target_repo_dir = (self.repos_dir / base_project).resolve()
        output_clone_dir, out_rel = await self.project_output(base_project, clone_folder_name)

        # Consolidated project specs folder
        project_spec_root = self.specs_dir / base_project
        project_modules_dir = project_spec_root / "modules"
        project_slices_dir = project_spec_root / "slices"
        project_cli_dir = project_spec_root / cli_subfolder
        for d in [project_spec_root, project_modules_dir, project_slices_dir, project_cli_dir]:
            d.mkdir(parents=True, exist_ok=True)
        live_log_file = project_spec_root / "live_log.jsonl"
        # Trim very old live logs when starting a new run so SSE tailing stays fast.
        if live_log_file.exists() and live_log_file.stat().st_size > 256_000:
            tail_lines = live_log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]
            live_log_file.write_text("\n".join(tail_lines) + "\n", encoding="utf-8")

        # -------------------------------------------------------------
        # STAGE 0: REPO INGESTION (BỎ REPO VÀO)
        # -------------------------------------------------------------
        await emit("system", f"🚀 Khởi động pipeline cho dự án: {base_project} -> {out_rel}/")
        await emit("stage", f"Bắt đầu Stage 0: Tiếp nhận repo nguồn '{base_project}'", {
            "stage_index": 0,
            "status": "active",
            "percent": 5,
            "project": base_project,
            "output_clone": f"{out_rel}/",
            "title": f"BỎ REPO VÀO: {base_project}"
        })

        if clean_source.startswith(("http://", "https://", "git@")):
            await emit("scanner", f"📥 Đang clone repository từ Git URL: {clean_source}...")
            if target_repo_dir.exists():
                shutil.rmtree(target_repo_dir)
            cmd = ["git", "clone", "--depth", "1", clean_source, str(target_repo_dir)]
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                err_msg = stderr.decode("utf-8", errors="replace")
                await emit("scanner", f"❌ Lỗi clone Git: {err_msg}")
                raise RuntimeError(f"Không thể clone Git URL '{clean_source}': {err_msg}")
            await emit("scanner", f"✔ Đã clone thành công vào: repos/{base_project}/")
        else:
            # Resolve local path
            cand = Path(clean_source).expanduser()
            if not cand.is_absolute():
                cand = (self.workspace / clean_source).resolve()
            else:
                cand = cand.resolve()

            if cand.exists() and cand.is_dir():
                if cand != target_repo_dir:
                    await emit("scanner", f"📂 Đang nạp repo từ thư mục máy: {cand}...")
                    if target_repo_dir.exists():
                        shutil.rmtree(target_repo_dir)
                    shutil.copytree(cand, target_repo_dir, symlinks=True, ignore=shutil.ignore_patterns(".git", "node_modules", ".venv", "__pycache__"))
                    await emit("scanner", f"✔ Đã sao chép vào: repos/{base_project}/")
                else:
                    await emit("scanner", f"✔ Sử dụng repository tại: repos/{base_project}/")
            elif target_repo_dir.exists():
                await emit("scanner", f"✔ Sử dụng repository có sẵn: repos/{base_project}/")
            elif (self.repos_dir / "pentamarket").exists():
                target_repo_dir = (self.repos_dir / "pentamarket").resolve()
                await emit("scanner", "✔ Sử dụng repository mặc định: repos/pentamarket/")
            else:
                raise RuntimeError(f"Không tìm thấy đường dẫn repo: {clean_source}")

        all_files = [p for p in target_repo_dir.rglob("*") if p.is_file() and ".git" not in p.parts]
        file_count = len(all_files)
        await emit("stage", f"Hoàn thành Stage 0: Đã nhận diện {file_count} tệp nguồn trong repos/{base_project}/.", {
            "stage_index": 0,
            "status": "completed",
            "percent": 15,
            "project": base_project,
            "output_clone": f"{out_rel}/",
            "file_count": file_count,
            "title": f"BỎ REPO VÀO: {base_project} ({file_count} files) ✔"
        })

        # -------------------------------------------------------------
        # STAGE 1: AST & DDL SCANNER (TREE-SITTER + SQLGLOT) (0% TOKEN)
        # -------------------------------------------------------------
        await emit("stage", "Bắt đầu Stage 1: Quét tĩnh Tree-sitter & SQLGlot (0% Token)", {
            "stage_index": 1, "status": "active", "percent": 22
        })

        graph_file = project_spec_root / "graph.json"
        repo_fp = _repo_scan_fingerprint(target_repo_dir)
        graph: dict[str, Any] | None = None
        if not force_rescan and graph_file.exists():
            try:
                cached_graph = json.loads(graph_file.read_text(encoding="utf-8"))
                if (
                    isinstance(cached_graph, dict)
                    and cached_graph.get("_scan_fingerprint") == repo_fp
                    and cached_graph.get("modules")
                ):
                    graph = cached_graph
            except (OSError, ValueError):
                graph = None

        if graph is None:
            await emit("scanner", f"[AST] Khởi chạy Tree-sitter scanner trên repos/{base_project}/...")
            builder = GraphBuilder(root_dir=target_repo_dir)
            graph = builder.build()
            graph["_scan_fingerprint"] = repo_fp
            builder.save_graph(graph_file)
            # Persist fingerprint alongside saved graph JSON
            graph_file.write_text(json.dumps(graph, indent=2, ensure_ascii=False), encoding="utf-8")
        else:
            await emit("scanner", f"♻ [AST Cache] Tái sử dụng specs/{base_project}/graph.json (repo không đổi, 0s quét lại).")

        func_count = graph.get("summary", {}).get("total_functions", 0) or sum(len(m.get("functions", [])) for m in graph.get("modules", {}).values())
        ddl_tables = list(graph.get("database", {}).get("tables", {}).keys())
        if not graph.get("modules"):
            raise RuntimeError(
                f"Không nhận diện được module nào trong repos/{base_project}/ "
                "(không có file nguồn được hỗ trợ). Kiểm tra đường dẫn repo hoặc ngôn ngữ nguồn."
            )

        graph_mods = sorted(graph.get("modules", {}).keys())
        graph_deps = {m: set(graph["modules"][m].get("dependencies", [])) & set(graph_mods) for m in graph_mods}
        # Edges an engineer put under contract (cli.py contract) no longer close a cycle: see load_contracts.
        contracts = load_contracts(project_spec_root)
        graph_bc = bounded_context_summary(graph_mods, {m: ds - contracts.get(m, set()) for m, ds in graph_deps.items()})

        await emit("scanner", f"✔ [Tree-sitter] Đã bóc tách {func_count} hàm và cấu trúc phụ thuộc.")
        await emit("scanner", f"✔ [SQLGlot] Chuẩn hóa DDL: {len(ddl_tables)} bảng ({', '.join(ddl_tables)}).")
        if graph_bc["dag_clean"]:
            await emit("scanner", f"✔ [Bounded-Context DAG] Tất cả {len(graph_mods)} module đều sạch vòng phụ thuộc.")
        else:
            groups_txt = "; ".join(" ↔ ".join(g) for g in graph_bc["cycle_groups"])
            await emit("system", f"⚠ [Bounded-Context DAG] Phát hiện {len(graph_bc['cycle_groups'])} cụm phụ thuộc vòng ({groups_txt}). Các module này chỉ xuất Spec và sẽ bị chặn trước Stage 4 cho tới khi tách interface hoặc gộp cụm.")
        await emit("scanner", f"✔ Lưu đồ thị tại: specs/{base_project}/graph.json")

        await emit("stage", f"Hoàn thành Stage 1: 0% Token, {func_count} hàm & {len(ddl_tables)} bảng DDL.", {
            "stage_index": 1,
            "status": "completed",
            "percent": 32,
            "func_count": func_count,
            "table_count": len(ddl_tables),
            "tables": ddl_tables,
            "dag_clean": graph_bc["dag_clean"],
            "cycle_groups": graph_bc["cycle_groups"],
            "title": "Tree-sitter AST & SQLGlot ✔"
        })

        # -------------------------------------------------------------
        # STAGE 2: REPOMIX SLICER (FEATURE SLICES)
        # -------------------------------------------------------------
        await emit("stage", "Bắt đầu Stage 2: Repomix Slicer chia nhỏ ngữ cảnh theo cụm tính năng", {
            "stage_index": 2, "status": "active", "percent": 40
        })

        slicer = RepomixSlicer(root_dir=target_repo_dir, output_dir=project_slices_dir)
        target_list = _parse_target_modules(target_module)
        # A targeted single or comma-separated batch run slices only those modules.
        slice_files = slicer.slice_from_graph(
            graph_file, target_modules=target_list or None, max_modules=max_modules
        )

        for s in slice_files:
            await emit("scanner", f"✂ [Repomix] Đóng gói ngữ cảnh: specs/{base_project}/slices/{s.name} ({s.stat().st_size} bytes)")
        if slicer.skipped_modules:
            await emit("system", f"⚠ Repo có {len(slice_files) + len(slicer.skipped_modules)} module; chế độ tự động xử lý {len(slice_files)} module lớn nhất. Bỏ qua (chạy riêng bằng Module Đích): {', '.join(slicer.skipped_modules[:30])}")

        await emit("stage", f"Hoàn thành Stage 2: Đã tách {len(slice_files)} gói slice_*.xml vào specs/{base_project}/slices/.", {
            "stage_index": 2,
            "status": "completed",
            "percent": 50,
            "slice_count": len(slice_files),
            "title": f"Repomix Slicer ({len(slice_files)} Feature Slices) ✔"
        })

        # -------------------------------------------------------------
        # STAGE 3: GITHUB SPEC KIT (SPEC-DRIVEN SDD)
        # -------------------------------------------------------------
        await emit("stage", "Bắt đầu Stage 3: GitHub Spec Kit (SDD) xây dựng Hiến Pháp & SPECs", {
            "stage_index": 3, "status": "active", "percent": 58
        })

        # Spec = facts from the scan (0 token) + AI-proposed rules that cite file:line (checked against the
        # real files) + whatever engineers edit. Stage 3 never overwrites engineer-owned fields.
        modules = [sf.stem.replace("slice_", "") for sf in slice_files]
        if not modules:
            raise RuntimeError("Stage 3: không có module nào để lập spec.")
        module_deps = {m: set(graph.get("modules", {}).get(m, {}).get("dependencies", [])) for m in modules}
        # Group into topological waves: dependencies finish before callers, while independent modules
        # within the same wave extract specs concurrently (max 3 workers) for faster batch runs.
        ordered_mods = build_order(modules, module_deps)
        remaining_s3 = set(ordered_mods)
        done_s3: set[str] = set()
        extract_waves: list[list[str]] = []
        while remaining_s3:
            wave = [m for m in ordered_mods if m in remaining_s3 and (module_deps.get(m, set()) & set(ordered_mods)) <= done_s3]
            if not wave:
                wave = [m for m in ordered_mods if m in remaining_s3]
            extract_waves.append(wave)
            done_s3.update(wave)
            remaining_s3 -= set(wave)

        extract_sem = asyncio.Semaphore(3)

        async def _process_spec_module(mod: str) -> None:
            facts = build_facts(graph, mod)
            spec = refresh_spec(project_modules_dir, mod, facts, target_stack)
            if not spec.get("rules_extracted"):
                async with extract_sem:
                    await emit("speckit", f"🔎 [Spec] AI đang trích luật nghiệp vụ cho {mod} (kèm file:dòng)...")
                    found = await extract_rules(
                        mod, target_repo_dir, facts["files"], self.rule_extractors, cwd=project_spec_root,
                        dependency_context=self._dependency_context(mod, module_deps, project_modules_dir),
                        checkpoint_path=project_modules_dir / f".extract_ckpt_{mod}.json",
                    )
                if "error" in found:
                    spec["extraction_error"] = found["error"]
                    await emit("system", f"⚠ [Spec] Không trích được luật cho {mod}: {found['error'][:300]}. Kỹ sư cần tự bổ sung.")
                else:
                    spec.update(interface=found["interface"], rules=found["rules"], questions=found["questions"],
                                rules_extracted=True, extracted_by=found["extracted_by"], extraction_chunks=found["chunks"],
                                legacy_tests=found.get("legacy_tests", []))
                    spec.pop("extraction_error", None)
                    unverified = sum(1 for r in found["rules"] if not r["source_verified"])
                    lt = found.get("legacy_tests", [])
                    lt_note = f", ghép {len(lt)} file test gốc làm Golden reference" if lt else ""
                    await emit("speckit", f"📄 [Spec] {mod}: {len(found['rules'])} luật ({unverified} trích dẫn không khớp nguồn), {len(found['questions'])} câu hỏi mở{lt_note}")
            # Re-check every citation each run: engineers edit them, and the legacy repo can change.
            for rule in spec.get("rules", []):
                rule["source_verified"] = verify_source(rule.get("source", ""), target_repo_dir, facts["files"])
            backup = write_brief(project_modules_dir, mod, spec)
            save_spec(spec_json_path(project_modules_dir, mod), spec)
            if backup:
                await emit("system", f"⚠ [Spec] spec_{mod}.md đã bị sửa tay: bản sửa được lưu ở {backup.name}. File .md luôn sinh từ {mod}.spec.json, hãy chuyển phần sửa vào JSON (hoặc cli.py answer).")

        for wave in extract_waves:
            await asyncio.gather(*(_process_spec_module(m) for m in wave))

        review = {m: review_state(project_modules_dir, m) for m in modules}
        approved_modules = [m for m in modules if review[m] == APPROVED]
        waiting_review = [
            {
                "module": m,
                "state": review[m],
                "spec": f"specs/{base_project}/modules/{m}.spec.json",
                "brief": f"specs/{base_project}/modules/spec_{m}.md",
            }
            for m in modules if review[m] != APPROVED
        ]
        await emit("stage", f"Hoàn thành Stage 3: {len(modules)} spec, {len(approved_modules)} đã được duyệt.", {
            "stage_index": 3,
            "status": "completed",
            "percent": 65,
            "spec_count": len(modules),
            "modules": modules,
            "review": review,
            "title": f"Spec ({len(approved_modules)}/{len(modules)} đã duyệt)"
        })

        if target_list:
            run_modules = [m for m in target_list if m in modules and m in approved_modules]
        else:
            run_modules = approved_modules
        # Dependencies first, so a module's worktree (branched from main) already contains what it uses.
        run_modules = [m for m in build_order(modules, module_deps) if m in run_modules]

        if waiting_review:
            await emit("system", f"📝 [CỔNG DUYỆT] {len(waiting_review)} module chờ kỹ sư duyệt spec: {', '.join(w['module'] for w in waiting_review)}. Duyệt: python cli.py approve --project {base_project} --module <tên> (hoặc --all)")
        if not run_modules:
            await emit("stage", "Dừng trước Stage 4: chờ kỹ sư duyệt spec (WAITING_REVIEW).", {
                "stage_index": 3,
                "status": "waiting_review",
                "percent": 65,
                "waiting_review": waiting_review,
                "title": "Chờ duyệt spec ✋"
            })
            return {
                "project_name": base_project,
                "target_stack": target_stack,
                "output_dir": str(output_clone_dir),
                "modules": modules,
                "status": "waiting_review",
                "waiting_review": waiting_review,
            }

        # -------------------------------------------------------------
        # STAGE 4: MULTI-CLI AI AGENT BLOCKS (AGY GOOGLE PRO)
        # -------------------------------------------------------------
        # Prepare CLI descriptors so the frontend immediately renders the N CLI square blocks
        cli_blocks_init = []
        for idx, mod in enumerate(modules):
            cli_blocks_init.append({
                "cli_id": f"CLI-{idx+1:02d}",
                "index": idx + 1,
                "module": mod,
                "status": "pending",
                "step_label": "Chờ kích hoạt..."
            })

        await emit("stage", f"Bắt đầu Stage 4: Khởi tạo {len(modules)} Khối CLI AI ({' → '.join(n for n, _ in self.agents)})", {
            "stage_index": 4,
            "status": "active",
            "percent": 70,
            "modules": modules,
            "cli_blocks": cli_blocks_init
        })

        # No root __init__.py: pytest would treat a worktree named after the module as that package
        # and import every test as <module>.<module>.tests (seen with Claude Haiku output).
        output_clone_dir.mkdir(parents=True, exist_ok=True)

        await emit("agy", f"⚡ [MULTI-CLI ORCHESTRATOR] Agents (ưu tiên → dự phòng): {' → '.join(name for name, _ in self.agents)}")
        await emit("agy", "🛡️ [QUYỀN] Claude: --permission-mode acceptEdits · agy: --mode accept-edits (chỉ ghi file)")
        await emit("agy", f"🤖 [SPAWN BLOCKS] Khởi tạo {len(modules)} khối CLI độc lập cho các module: {', '.join(m.upper() for m in modules)}")

        completed_cli_sessions = []
        # Whole-repo graph, not just this run's modules: a --module run must still see its cycle peers.
        run_bc = graph_bc

        def stack_session(m: str) -> dict[str, Any]:
            sf = project_cli_dir / f"cli_{m}.json"
            if sf.exists():
                try:
                    data = json.loads(sf.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
                except (OSError, ValueError):
                    pass
            return latest_session(project_spec_root, m) or {}

        def is_merged(m: str) -> bool:
            s = stack_session(m)
            return s.get("status") == "MERGED" and s.get("spec_sha256") == brief_sha256(project_modules_dir, m)

        # A consumer built against a contract is re-queued once its provider merges, to wire the real code.
        # Independent modules within the same topological wave run concurrently in isolated git worktrees,
        # sharing a single `repo_lock` ONLY for fast git worktree add / merge operations on `main`.
        run_queue, rewired = list(run_modules), set()
        rewire_next: list[str] = []
        repo_lock = asyncio.Lock()
        build_sem = asyncio.Semaphore(max(1, max_parallel))
        active_running: set[str] = set()
        running_started_at = datetime.now(UTC).isoformat()
        completed_counter = 0

        def _sync_running_marker() -> None:
            marker = running_path(project_spec_root)
            if active_running:
                ordered_active = sorted(active_running)
                marker.write_text(
                    json.dumps({
                        "module": ", ".join(ordered_active),
                        "active_modules": ordered_active,
                        "started_at": running_started_at,
                    }),
                    encoding="utf-8",
                )
            else:
                marker.unlink(missing_ok=True)

        async def _run_one_module(idx: int, mod: str) -> None:
            nonlocal completed_counter
            orig_idx = modules.index(mod) if mod in modules else idx
            cli_id = f"CLI-{orig_idx+1:02d}"
            cap_mod = "".join(part.capitalize() for part in mod.split("_"))
            mod_spec_file = project_modules_dir / f"spec_{mod}.md"
            mod_slice_file = project_slices_dir / f"slice_{mod}.xml"
            cached_session_file = project_cli_dir / f"cli_{mod}.json"

            spec_text = mod_spec_file.read_text(encoding="utf-8") if mod_spec_file.exists() else f"# Spec {mod}"
            slice_text = mod_slice_file.read_text(encoding="utf-8") if mod_slice_file.exists() else f"<slice>{mod}</slice>"

            if target_stack == "laravel":
                cmd_str = (
                    f'{self.agy_cli} -p "Hãy suy luận và phân tích kiến trúc để chuyển đổi module \'{mod}\' '
                    f'sang Laravel 11 REST API: Controller, Eloquent Model, Service Layer, Migrations, và Feature Tests..." '
                    f'--mode accept-edits --model {AGENT_MODEL}'
                )
                steps_state = [
                    {
                        "step": 1,
                        "title": "Kích hoạt Phiên CLI Headless (Laravel 11 Mode)",
                        "detail": f"Khởi chạy tiến trình độc lập {cli_id} với cờ --mode accept-edits",
                        "status": "active"
                    },
                    {
                        "step": 2,
                        "title": "Nạp One-Shot Context (Spec Kit Laravel + Slice)",
                        "detail": f"Đọc spec_{mod}.md ({len(spec_text)} chars) + slice_{mod}.xml ({len(slice_text)} chars)",
                        "status": "pending"
                    },
                    {
                        "step": 3,
                        "title": "Suy Luận Kiến Trúc (Eloquent Models & API Controllers)",
                        "detail": "Phân tích nghiệp vụ, tách Model Eloquent, Controller REST & Service Layer",
                        "status": "pending"
                    },
                    {
                        "step": 4,
                        "title": "Sinh Mã Nguồn Laravel 11 & Feature Tests (Pest/PHPUnit)",
                        "detail": "Tạo Model.php, Controller.php, Service.php, Test.php",
                        "status": "pending"
                    }
                ]
            elif target_stack == "typescript":
                cmd_str = (
                    f'{self.agy_cli} -p "Hãy suy luận và phân tích kiến trúc để tái cấu trúc module \'{mod}\' '
                    f'sang TypeScript (Node / Clean Architecture)..." '
                    f'--mode accept-edits --model {AGENT_MODEL}'
                )
                steps_state = [
                    {
                        "step": 1,
                        "title": "Kích hoạt Phiên CLI Headless (TypeScript Mode)",
                        "detail": f"Khởi chạy tiến trình độc lập {cli_id} với cờ --mode accept-edits",
                        "status": "active"
                    },
                    {
                        "step": 2,
                        "title": "Nạp One-Shot Context (Spec Kit TS + Slice)",
                        "detail": f"Đọc spec_{mod}.md ({len(spec_text)} chars) + slice_{mod}.xml ({len(slice_text)} chars)",
                        "status": "pending"
                    },
                    {
                        "step": 3,
                        "title": "Suy Luận Kiến Trúc (Type Interfaces & Services)",
                        "detail": "Phân tích nghiệp vụ, xây dựng interface và DI services",
                        "status": "pending"
                    },
                    {
                        "step": 4,
                        "title": "Sinh Mã Nguồn TypeScript & Jest Tests",
                        "detail": "Tạo types.ts, service.ts, controller.ts, test.ts",
                        "status": "pending"
                    }
                ]
            elif target_stack == "rust":
                cmd_str = (
                    f'{self.agy_cli} -p "Hãy suy luận và phân tích kiến trúc để chuyển đổi module \'{mod}\' '
                    f'sang Rust (Axum + Tokio + Serde): Models, Repository, Service Layer, Handlers, và Integration Tests..." '
                    f'--mode accept-edits --model {AGENT_MODEL}'
                )
                steps_state = [
                    {
                        "step": 1,
                        "title": "Kích hoạt Phiên CLI Headless (Rust Axum Mode)",
                        "detail": f"Khởi chạy tiến trình độc lập {cli_id} với cờ --mode accept-edits",
                        "status": "active"
                    },
                    {
                        "step": 2,
                        "title": "Nạp One-Shot Context (Spec Kit Rust + Slice)",
                        "detail": f"Đọc spec_{mod}.md ({len(spec_text)} chars) + slice_{mod}.xml ({len(slice_text)} chars)",
                        "status": "pending"
                    },
                    {
                        "step": 3,
                        "title": "Suy Luận Kiến Trúc (Structs, Trait Bounds & Axum Handlers)",
                        "detail": "Phân tích nghiệp vụ, tách DTOs, Repository Trait & Memory-safe Async Services",
                        "status": "pending"
                    },
                    {
                        "step": 4,
                        "title": "Sinh Mã Nguồn Rust & Tokio Tests (Cargo)",
                        "detail": "Tạo Cargo.toml, models.rs, repository.rs, services.rs, handlers.rs",
                        "status": "pending"
                    }
                ]
            elif target_stack == "golang":
                cmd_str = (
                    f'{self.agy_cli} -p "Hãy suy luận và phân tích kiến trúc để chuyển đổi module \'{mod}\' '
                    f'sang Golang (Gin + GORM): Entity, Repository, Service Layer, Handlers, và Unit Tests..." '
                    f'--mode accept-edits --model {AGENT_MODEL}'
                )
                steps_state = [
                    {
                        "step": 1,
                        "title": "Kích hoạt Phiên CLI Headless (Golang Gin Mode)",
                        "detail": f"Khởi chạy tiến trình độc lập {cli_id} với cờ --mode accept-edits",
                        "status": "active"
                    },
                    {
                        "step": 2,
                        "title": "Nạp One-Shot Context (Spec Kit Go + Slice)",
                        "detail": f"Đọc spec_{mod}.md ({len(spec_text)} chars) + slice_{mod}.xml ({len(slice_text)} chars)",
                        "status": "pending"
                    },
                    {
                        "step": 3,
                        "title": "Suy Luận Kiến Trúc (Structs, Interfaces & Gin Handlers)",
                        "detail": "Phân tích nghiệp vụ, thiết kế entity, service interface và router",
                        "status": "pending"
                    },
                    {
                        "step": 4,
                        "title": "Sinh Mã Nguồn Go & Go Tests",
                        "detail": "Tạo go.mod, entity.go, repository.go, service.go, handler.go",
                        "status": "pending"
                    }
                ]
            else:
                cmd_str = (
                    f'{self.agy_cli} -p "Hãy suy luận và phân tích kiến trúc để di chuyển module \'{mod}\' '
                    f'vào Clean Architecture {clone_folder_name}/{mod}..." '
                    f'--mode accept-edits --model {AGENT_MODEL}'
                )
                step4_detail = f"Tạo mã nguồn {stack_label} (Clean Architecture & Tests)"
                if target_stack == "laravel":
                    step4_detail = "Tạo Model.php, Controller.php, Service.php, Test.php"
                elif target_stack == "rust":
                    step4_detail = "Tạo models.rs, repository.rs, services.rs, handlers.rs, Cargo.toml"
                elif target_stack == "golang":
                    step4_detail = "Tạo entity.go, repository.go, service.go, handler.go, go.mod"
                elif target_stack == "typescript":
                    step4_detail = "Tạo types.ts, service.ts, controller.ts, test.ts"
                elif target_stack == "fastapi":
                    step4_detail = "Tạo models.py, schemas.py, repository.py, service.py, router.py"
                elif target_stack in ("python", "refactor"):
                    step4_detail = f"Tạo models.py, repository.py, service.py, tests/test_{mod}.py"

                steps_state = [
                    {
                        "step": 1,
                        "title": "Kích hoạt Phiên CLI Headless (0% hỏi quyền)",
                        "detail": f"Khởi chạy tiến trình độc lập {cli_id} với cờ --mode accept-edits",
                        "status": "active"
                    },
                    {
                        "step": 2,
                        "title": "Nạp One-Shot Context (Spec Kit + Repomix Slice)",
                        "detail": f"Đọc spec_{mod}.md ({len(spec_text)} chars) + slice_{mod}.xml ({len(slice_text)} chars)",
                        "status": "pending"
                    },
                    {
                        "step": 3,
                        "title": "Suy Luận Kiến Trúc & Hoạch Định (Gemini CLI Thinking)",
                        "detail": f"Phân tích nghiệp vụ, tách DTOs, thiết kế bảng dữ liệu & luồng {stack_label}",
                        "status": "pending"
                    },
                    {
                        "step": 4,
                        "title": f"Sinh Mã Nguồn {stack_label} & Kiểm Thử TDD",
                        "detail": step4_detail,
                        "status": "pending"
                    }
                ]

            # Display the actual configured primary agent command rather than a hardcoded preview.
            if self.agents:
                primary_name, primary_cmd = self.agents[0]
                if primary_name == "claude":
                    cmd_str = (
                        f"claude --permission-mode acceptEdits --strict-mcp-config "
                        f"--model {CLAUDE_MODEL} --effort {CLAUDE_EFFORT} "
                        f"(retry: {CLAUDE_RETRY_EFFORT} | fallback: agy/{AGENT_MODEL}) -> {mod} [{stack_label}]"
                    )
                else:
                    fallback_note = f" | retry/fallback: claude/{CLAUDE_MODEL}-{CLAUDE_RETRY_EFFORT}" if len(self.agents) > 1 else ""
                    cmd_str = (
                        f"{Path(primary_cmd[0]).name} --mode accept-edits --model {AGENT_MODEL}"
                        f"{fallback_note} -> {mod} [{stack_label}]"
                    )

            # Step 1: Notify UI that this CLI Square Block is now ACTIVE
            await emit("cli_block", f"⚡ [{cli_id}] Kích hoạt tiến trình CLI cho module {mod.upper()}", {
                "cli_id": cli_id,
                "index": idx + 1,
                "module": mod,
                "project": base_project,
                "status": "running",
                "step_label": "Bước 1/4: Kích hoạt CLI...",
                "command": cmd_str,
                "steps": steps_state,
                "context_stats": {
                    "spec_file": f"specs/{base_project}/modules/spec_{mod}.md",
                    "spec_chars": len(spec_text),
                    "slice_file": f"specs/{base_project}/slices/slice_{mod}.xml",
                    "slice_chars": len(slice_text)
                }
            })
            await emit("agy", "\n=======================================================")
            await emit("agy", f"▶ [{cli_id}] KÍCH HOẠT KHỐI CLI MODULE: {mod.upper()} -> {out_rel}/{mod}/")
            await emit("agy", f"  $ {cmd_str}")
            await asyncio.sleep(0.3)

            # Step 2: Context loading
            steps_state[0]["status"] = "done"
            steps_state[1]["status"] = "active"
            await emit("cli_block", f"📝 [{cli_id}] Nạp One-Shot Context cho {mod.upper()}", {
                "cli_id": cli_id,
                "module": mod,
                "status": "context",
                "step_label": "Bước 2/4: Nạp Spec & Slice...",
                "steps": steps_state
            })
            await emit("agy", f"📝 [{cli_id}] Nạp One-Shot Context: spec_{mod}.md ({len(spec_text)} chars) + slice_{mod}.xml ({len(slice_text)} chars)")
            await asyncio.sleep(0.3)

            # Step 3: Reasoning
            steps_state[1]["status"] = "done"
            steps_state[2]["status"] = "active"
            await emit("cli_block", f"🧠 [{cli_id}] Đang suy luận kiến trúc module {mod.upper()}...", {
                "cli_id": cli_id,
                "module": mod,
                "status": "reasoning",
                "step_label": "Bước 3/4: Đang suy luận...",
                "steps": steps_state
            })
            await emit("agy", f"🧠 [{cli_id}] Bắt đầu luồng suy luận kiến trúc của AI agent...")

            reasoning_lines: list[str] = []

            # Re-runs reuse modules that already passed the gate and were merged (force_live re-builds them).
            if use_cached_cli_if_available and cached_session_file.exists():
                try:
                    cached_payload = json.loads(cached_session_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    cached_payload = {}
                # Reuse only if it was built from exactly the spec approved now, and no contract it was built
                # against changed or got its real implementation merged since (then it must be rebuilt/wired).
                stale_contracts = [p for p, sha in (cached_payload.get("contracts") or {}).items()
                                   if sha != brief_sha256(project_modules_dir, p) or is_merged(p)]
                if (cached_payload.get("status") == "MERGED" and not stale_contracts
                        and cached_payload.get("spec_sha256") == brief_sha256(project_modules_dir, mod)):
                    completed_cli_sessions.append(cached_payload)
                    completed_counter += 1
                    await emit("cli_block", f"♻ [{cli_id}] {mod.upper()} đã merge ở lần chạy trước, giữ nguyên", cached_payload)
                    return

            # Bounded-Context Gate: cyclic clusters deadlock when built one module at a time.
            # Require the engineer to split a shared contract/interface or merge the cycle before Stage 4.
            cycle_peers = run_bc["cycle_peers"].get(mod, [])
            if cycle_peers:
                summary = (
                    f"Bounded-Context Gate: circular dependency with {', '.join(cycle_peers)} "
                    "(tách interface chung hoặc gộp cụm trước khi vào Stage 4)"
                )
                blocked_cycle = {
                    "cli_id": cli_id, "module": mod, "project": base_project, "target_stack": target_stack,
                    "output_module_dir": f"{out_rel}/{mod}", "status": "BLOCKED_CYCLE",
                    "build": {"status": "BLOCKED_CYCLE", "summary": summary, "cycle_peers": cycle_peers},
                    "spec_sha256": brief_sha256(project_modules_dir, mod),
                }
                cached_session_file.write_text(json.dumps(blocked_cycle, ensure_ascii=False, indent=2), encoding="utf-8")
                completed_cli_sessions.append(blocked_cycle)
                completed_counter += 1
                await emit("system", f"⛔ [{cli_id}] [Bounded-Context Gate] {mod.upper()}: {summary}.")
                return

            # Don't build on top of a dependency that isn't merged: the agent would re-implement it inside this
            # module (seen with Haiku: juchu grew its own copy of zeikin's tax logic when zeikin failed).
            # Under contract, an approved provider spec stands in for the merged code (pinned by its hash below).
            under_contract = {d for d in contracts.get(mod, set()) if review_state(project_modules_dir, d) == APPROVED}
            unmet = sorted(
                d for d in module_deps.get(mod, set())
                if d in graph_mods and d not in under_contract and not is_merged(d)
            )
            pending_contracts = {d: brief_sha256(project_modules_dir, d) for d in sorted(under_contract) if not is_merged(d)}
            if unmet:
                blocked = {
                    "cli_id": cli_id, "module": mod, "project": base_project, "target_stack": target_stack,
                    "output_module_dir": f"{out_rel}/{mod}", "status": "BLOCKED",
                    "build": {"status": "BLOCKED", "summary": f"dependency not merged: {', '.join(unmet)}"},
                    "spec_sha256": brief_sha256(project_modules_dir, mod),
                }
                cached_session_file.write_text(json.dumps(blocked, ensure_ascii=False, indent=2), encoding="utf-8")
                completed_cli_sessions.append(blocked)
                completed_counter += 1
                await emit("system", f"⏸ [{cli_id}] {mod.upper()} chưa build: phụ thuộc chưa merge ({', '.join(unmet)}).")
                return

            stack_file_spec = f"{mod}/models.py, {mod}/repository.py, {mod}/service.py, {mod}/tests/test_{mod}.py"
            if target_stack == "rust":
                stack_file_spec = f"{mod}/Cargo.toml, {mod}/src/models.rs, {mod}/src/repository.rs, {mod}/src/services.rs, {mod}/src/handlers.rs (Axum), {mod}/tests/test_{mod}.rs (Tokio)"
            elif target_stack == "golang":
                stack_file_spec = f"{mod}/go.mod, {mod}/entity.go, {mod}/repository.go, {mod}/service.go, {mod}/handler.go (Gin), {mod}/service_test.go"
            elif target_stack == "laravel":
                stack_file_spec = f"app/Models/{cap_mod}.php, app/Http/Controllers/Api/{cap_mod}Controller.php, app/Services/{cap_mod}Service.php, tests/Feature/{cap_mod}ApiTest.php"
            elif target_stack == "typescript":
                stack_file_spec = f"{mod}/types.ts, {mod}/repository.ts, {mod}/service.ts, {mod}/controller.ts, {mod}/{mod}.test.ts, {mod}/tsconfig.json, {mod}/package.json"
            # The approved plan wins over the default layout: no persistence -> no data-access files.
            approved_spec = load_spec(spec_json_path(project_modules_dir, mod)) or {}
            plan = approved_spec.get("plan", {})
            cases = acceptance_cases(approved_spec) if target_stack in ACCEPTANCE_STACKS else None
            await emit("agy", f"🧪 [{cli_id}] Spec acceptance: "
                       + (f"{len(cases)} ca test từ ví dụ trong spec" if cases is not None else f"chưa hỗ trợ stack {target_stack}"))
            if plan.get("persistence") == "none":
                stack_file_spec = ", ".join(
                    p for p in stack_file_spec.split(", ") if "repository" not in p.lower() and "app/Models/" not in p
                )

            async def on_agent_line(text_line: str, _cli_id: str = cli_id, _mod: str = mod,
                                    _lines: list[str] = reasoning_lines) -> None:
                _lines.append(text_line)
                await emit("agy", f"  [{_cli_id}] {text_line}")
                await emit("cli_reasoning", text_line, {
                    "cli_id": _cli_id,
                    "module": _mod,
                    "line": text_line,
                    "line_count": len(_lines)
                })

            steps_state[2]["status"] = "done"
            steps_state[3]["status"] = "active"
            await emit("cli_block", f"✍️ [{cli_id}] AI đang viết code {mod.upper()} ({stack_label}) trong worktree riêng...", {
                "cli_id": cli_id,
                "module": mod,
                "status": "coding",
                "step_label": "Bước 4/4: AI viết code + Pre-CI gate...",
                "steps": steps_state
            })

            # The Kanban board shows all active modules in "AI đang làm" while markers exist.
            merged_on_disk = {d for d in module_deps.get(mod, set()) if is_merged(d)}
            async with build_sem:
                active_running.add(mod)
                _sync_running_marker()
                try:
                    build = await build_module(
                        module=mod,
                        output_repo=output_clone_dir,
                        worktrees_root=output_clone_dir.parent / ".worktrees" / clone_folder_name,
                        agents=self.agents,
                        retry_agents=self._retry_agents_for(),
                        spec_path=mod_spec_file,
                        spec_json_path=spec_json_path(project_modules_dir, mod),
                        slice_path=mod_slice_file,
                        stack=target_stack,
                        stack_label=stack_label,
                        file_layout=stack_file_spec,
                        workspace_root=self.workspace,
                        on_line=on_agent_line,
                        acceptance_cases=cases,
                        dependency_note=self._dependency_note(
                            mod, module_deps, project_modules_dir, completed_cli_sessions,
                            set(pending_contracts), stack=target_stack, merged_names=merged_on_disk,
                        ),
                        custom_instructions=custom_instructions,
                        repo_lock=repo_lock,
                    )
                finally:
                    active_running.discard(mod)
                    _sync_running_marker()
            gen_files = build.get("preview", {})
            steps_state[3]["status"] = "done" if build["status"] == "MERGED" else "failed"
            steps_state[3]["detail"] = build["summary"]
            step_done_label = "✔ Gate PASS, đã merge" if build["status"] == "MERGED" else f"⚠ {build['status']}"
            if build["status"] != "MERGED":
                await emit("system", f"⚠ [{cli_id}] {mod.upper()}: {build['status']} — {build['summary']}. Hoàn tác: {build.get('revert_command') or '-'}")

            used_retry = any(a.get("model_tier") == "retry" for a in build.get("attempts") or [])
            effort_desc = f"{CLAUDE_EFFORT}→{CLAUDE_RETRY_EFFORT}" if used_retry else CLAUDE_EFFORT
            session_payload = {
                "cli_id": cli_id,
                "index": idx + 1,
                "module": mod,
                "target_stack": target_stack,
                "project": base_project,
                "output_module_dir": f"{out_rel}/{mod}",
                "status": build["status"],
                "build": {k: v for k, v in build.items() if k != "preview"},
                "step_label": step_done_label,
                "model": f"Claude Code ({CLAUDE_MODEL}, {effort_desc})" if build.get("agent") == "claude" else f"{AGENT_MODEL} (Google Pro / agy)",
                "command": cmd_str,
                "context_stats": {
                    "spec_file": f"specs/{base_project}/modules/spec_{mod}.md",
                    "spec_chars": len(spec_text),
                    "brief_stats": build.get("brief_stats") or {},
                    "slice_file": f"specs/{base_project}/slices/slice_{mod}.xml",
                    "slice_chars": len(slice_text)
                },
                "steps": steps_state,
                "reasoning_lines": reasoning_lines,
                "reasoning_markdown": "\n".join(reasoning_lines),
                "generated_files": gen_files,
                "spec_sha256": brief_sha256(project_modules_dir, mod),
                "contracts": pending_contracts,  # provider -> its spec hash this build coded against
            }

            cached_session_file.write_text(json.dumps(session_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            completed_cli_sessions.append(session_payload)
            if pending_contracts:
                await emit("system", f"📜 [{cli_id}] {mod.upper()} build theo hợp đồng của {', '.join(pending_contracts)}: "
                                     "sẽ build lại với code thật khi các module đó merge.")
            if build["status"] == "MERGED":
                for s in completed_cli_sessions:
                    consumer = s.get("module")
                    if s.get("status") == "MERGED" and mod in (s.get("contracts") or {}) and consumer not in rewired:
                        rewired.add(consumer)
                        rewire_next.append(consumer)
                        await emit("system", f"🔌 {consumer.upper()}: {mod} đã merge → build lại để nối code thật thay cho hợp đồng.")

            completed_counter += 1
            prog_pct = 70 + int((completed_counter / max(1, len(run_queue) + len(rewire_next))) * 16)
            await emit("cli_block", f"✔ [{cli_id}] Hoàn thành module {mod.upper()} ({len(reasoning_lines)} dòng suy luận, {len(gen_files)} files)", session_payload)
            await emit("agy", f"✔ [{cli_id}] Hoàn tất module {mod} ({stack_label}): {', '.join(gen_files.keys())}")
            await emit("stage", f"Đang chạy Stage 4: Hoàn thành {completed_counter}/{len(run_queue) + len(rewire_next)} Khối CLI ({mod.upper()})", {
                "stage_index": 4,
                "status": "active",
                "percent": prog_pct
            })

        # Partition run_queue into dependency waves; run each wave concurrently (up to max_parallel worktrees).
        pending_wave_mods = list(run_queue)
        done_wave_mods: set[str] = set()
        global_idx = 0
        while pending_wave_mods:
            pending_set = set(pending_wave_mods)
            wave = [
                m for m in pending_wave_mods
                if not ((module_deps.get(m, set()) - contracts.get(m, set())) & (pending_set - done_wave_mods))
            ]
            if not wave:
                wave = [pending_wave_mods[0]]
            wave_indexed = []
            for m in wave:
                wave_indexed.append((global_idx, m))
                global_idx += 1
            if len(wave_indexed) > 1 and max_parallel > 1:
                await emit("system", f"⚡ [Parallel Stage 4] Chạy song song {min(len(wave_indexed), max_parallel)} worktree cho wave ({len(wave_indexed)} module): {', '.join(m for _, m in wave_indexed)}")
                await asyncio.gather(*(_run_one_module(i, m) for i, m in wave_indexed))
            else:
                for i, m in wave_indexed:
                    await _run_one_module(i, m)
            done_wave_mods.update(wave)
            pending_wave_mods = [m for m in pending_wave_mods if m not in done_wave_mods]
            if not pending_wave_mods and rewire_next:
                done_wave_mods.difference_update(rewire_next)
                pending_wave_mods.extend(rewire_next)
                rewire_next.clear()

        # A consumer wired after its contract provider merged has two sessions: keep the last per module.
        completed_cli_sessions = list({s["module"]: s for s in completed_cli_sessions}.values())
        merged_count = sum(1 for s in completed_cli_sessions if s.get("status") == "MERGED")
        blocked_count = sum(1 for s in completed_cli_sessions if s.get("status") in ("BLOCKED", "BLOCKED_CYCLE"))
        failed_count = len(completed_cli_sessions) - merged_count - blocked_count
        stage4_detail = (
            f"Hoàn thành Stage 4: {merged_count}/{len(run_modules)} module PASS Gate & merge"
            + (f" ({failed_count} cần xem lại, {blocked_count} bị chặn)" if (failed_count or blocked_count) else ".")
        )
        await emit("stage", stage4_detail, {
            "stage_index": 4,
            "status": "completed",
            "percent": 86,
            "merged": merged_count,
            "blocked": blocked_count,
            "failed": failed_count,
            "title": f"Bounded Build ({merged_count}/{len(run_modules)} merged) ✔"
        })

        # -------------------------------------------------------------
        # STAGE 5: REAL PRE-CI/CD QUALITY GATES (BIOME V2 + POLYGLOT)
        # -------------------------------------------------------------
        await emit("stage", f"Bắt đầu Stage 5: Pre-CI/CD Production AI Gates ({stack_label})", {
            "stage_index": 5, "status": "active", "percent": 90
        })

        # Integration check of main after all merges (each module already passed its own gate).
        gate_runner = PreCIGateRunner(workspace_root=self.workspace)
        gate_report = await asyncio.to_thread(
            gate_runner.run,
            output_clone_dir,
            target_stack if target_stack in GATE_STACKS else "auto",
        )

        for gate in gate_report.gates:
            icon = "✔" if gate.status == GateStatus.PASS else ("❌" if gate.status == GateStatus.FAIL else "⏭")
            await emit("pytest", f"{icon} [{gate.name}] {gate.status.value} ({gate.duration_ms}ms) — {gate.summary}")
            for diag in gate.diagnostics[:10]:
                loc = f"{diag.file}:{diag.line}" if diag.line else diag.file
                await emit("pytest", f"    • {loc} ({diag.rule}): {diag.message}")

        gate_2_passed = any(g.gate_id == "gate_2" and g.status == GateStatus.PASS for g in gate_report.gates)
        total_passed = sum(1 for g in gate_report.gates if g.status == GateStatus.PASS) if gate_2_passed else 0
        if gate_report.overall_status != "PASS":
            await emit("stage", "Stage 5 thất bại: Pre-CI/CD Gate đã chặn Git Commit.", {
                "stage_index": 5,
                "status": "failed",
                "percent": 95,
                "gate_report": gate_report.model_dump(),
                "title": "Pre-CI/CD Gate BLOCKED ❌"
            })
            await emit("system", "🛑 Pre-CI/CD Quality Gate phát hiện lỗi — đã chặn Stage 6 (Git Auto-Commit) để bảo vệ nhánh chính.")
            return {
                "project_name": base_project,
                "target_stack": target_stack,
                "output_dir": str(output_clone_dir),
                "modules": modules,
                "cli_sessions": len(completed_cli_sessions),
                "tests_passed": total_passed,
                "status": "failed_quality_gate",
                "gate_report": gate_report.model_dump(),
                "failed_diagnostics_prompt": gate_report.failed_diagnostics_prompt,
            }

        # Integration: re-run every merged module's spec acceptance cases on main. Each module passed in its
        # own worktree, but a module merged later can still break one merged earlier (shared files, deps).
        integration_failures = []
        if target_stack in ACCEPTANCE_STACKS:
            # Every merged module for this stack, not just this run's: a targeted re-run of one module can break others.
            all_spec_mods = sorted(
                set(modules) | {p.name[: -len(".spec.json")] for p in project_modules_dir.glob("*.spec.json")}
            )
            merged_modules = [m for m in all_spec_mods if is_merged(m)]
            for mod in merged_modules:
                cases = acceptance_cases(load_spec(spec_json_path(project_modules_dir, mod)) or {})
                if not cases:
                    continue
                suite = write_suite(output_clone_dir.parent / ".worktrees" / clone_folder_name / f".acceptance-main-{mod}", mod, cases)
                ok, feedback, summary, _ = await asyncio.to_thread(run_suite, suite, output_clone_dir, target_stack, mod)
                await emit("pytest", f"{'✔' if ok else '❌'} [Integration] {mod} trên main: {summary}")
                if not ok:
                    integration_failures.append({"module": mod, "summary": summary, "feedback": feedback[:2000]})
        if integration_failures:
            await emit("stage", f"Stage 5 thất bại: {len(integration_failures)} module hỏng sau khi gộp vào main.", {
                "stage_index": 5,
                "status": "failed",
                "percent": 95,
                "integration_failures": integration_failures,
                "title": "Integration FAIL ❌"
            })
            return {
                "project_name": base_project,
                "target_stack": target_stack,
                "output_dir": str(output_clone_dir),
                "modules": modules,
                "cli_sessions": len(completed_cli_sessions),
                "status": "failed_integration",
                "integration_failures": integration_failures,
                "gate_report": gate_report.model_dump(),
            }

        needs_review = [
            {"module": s.get("module"), **{k: (s.get("build") or {}).get(k) for k in ("status", "summary", "worktree", "revert_command")}}
            for s in completed_cli_sessions
            if s.get("status") != "MERGED"
        ]
        if needs_review:
            await emit("stage", f"Stage 5: {len(needs_review)} module cần kỹ sư xem lại (chưa merge vào main).", {
                "stage_index": 5,
                "status": "failed",
                "percent": 95,
                "needs_review": needs_review,
                "gate_report": gate_report.model_dump(),
                "title": f"NEEDS_HUMAN_REVIEW ({len(needs_review)} module) ⚠"
            })
            return {
                "project_name": base_project,
                "target_stack": target_stack,
                "output_dir": str(output_clone_dir),
                "modules": modules,
                "cli_sessions": len(completed_cli_sessions),
                "tests_passed": total_passed,
                "status": "needs_human_review",
                "needs_review": needs_review,
                "gate_report": gate_report.model_dump(),
            }

        await emit("stage", f"Hoàn thành Stage 5: Pre-CI/CD Production AI Gate PASS ({total_passed} gates active PASS).", {
            "stage_index": 5,
            "status": "completed",
            "percent": 95,
            "passed_tests": total_passed,
            "gate_report": gate_report.model_dump(),
            "title": f"Pre-CI/CD Gate PASS ({total_passed} Active Gates) ✔"
        })

        # -------------------------------------------------------------
        # STAGE 6: FINISH & AUTO GIT COMMIT
        # -------------------------------------------------------------
        await emit("stage", f"Bắt đầu Stage 6: Đóng gói & Auto Commit Git vào {out_rel}/", {
            "stage_index": 6, "status": "active", "percent": 98
        })

        # Each module was already committed + merged in its own repo by Stage 4; just report it.
        _, git_log = await git(output_clone_dir, "log", "--oneline", "-n", "10")
        if git_log:
            await emit("system", f"📌 [GIT] {out_rel}:\n{git_log}")

        await emit("stage", f"Hoàn tất toàn bộ pipeline: Mã nguồn sẵn sàng tại {out_rel}/", {
            "stage_index": 6,
            "status": "completed",
            "percent": 100,
            "output_clone": f"{out_rel}/",
            "title": f"KẾT THÚC: {out_rel}/ ✔"
        })
        await emit("system", f"🎉 Toàn bộ quy trình hoàn tất 100%! Đích đến: {out_rel}/")

        return {
            "project_name": base_project,
            "target_stack": target_stack,
            "output_dir": str(output_clone_dir),
            "modules": modules,
            "cli_sessions": len(completed_cli_sessions),
            "tests_passed": total_passed,
            # Built modules are merged, but others still wait for spec approval: not a finished migration.
            "status": "waiting_review" if waiting_review else "success",
            "waiting_review": waiting_review,
            "gate_report": gate_report.model_dump(),
        }

    def _retry_agents_for(self) -> list[tuple[str, list[str]]] | None:
        """Derive escalated retry tier from `self.agents` (pstack-models / cross-model retry).

        - When `agy` (Hydrogen XHigh) is primary and `claude` is configured as fallback: Attempt 2+
          escalates cross-model to `claude` (`opus`, `xhigh`) first, then `agy` second.
        - When `claude` is primary: Attempt 2+ bumps `--effort` to `CLAUDE_RETRY_EFFORT` (`xhigh`).
        - When `self.agents` is overridden with fake/custom CLIs in tests: returns None (zero leakage).
        """
        escalated: list[tuple[str, list[str]]] = []
        changed = False
        for name, cmd in self.agents:
            new_cmd = list(cmd)
            if name == "claude" and "--effort" in new_cmd:
                idx = new_cmd.index("--effort")
                if idx + 1 < len(new_cmd) and new_cmd[idx + 1] != CLAUDE_RETRY_EFFORT:
                    new_cmd[idx + 1] = CLAUDE_RETRY_EFFORT
                    changed = True
            escalated.append((name, new_cmd))
        names = [n for n, _ in escalated]
        if names and names[0] == "agy" and "claude" in names:
            claude_entry = next(a for a in escalated if a[0] == "claude")
            others = [a for a in escalated if a[0] != "claude"]
            return [claude_entry, *others]
        return escalated if changed else None

    def prefer_agents(self, names: list[str]) -> None:
        """Use only these agents, in this order (e.g. ["agy"] or ["agy", "claude"]), for coding and rule extraction."""
        rank = {n: i for i, n in enumerate(names)}
        agents = sorted((a for a in self.agents if a[0] in rank), key=lambda a: rank[a[0]])
        extractors = sorted((e for e in self.rule_extractors if e[0] in rank), key=lambda e: rank[e[0]])
        if not agents:
            raise ValueError(f"No installed agent among {names}; available: {[a[0] for a in self.agents]}")
        self.agents, self.rule_extractors = agents, extractors

    @staticmethod
    def _dependency_context(mod: str, module_deps: dict[str, set], modules_dir: Path) -> str:
        """Interfaces and rules of the modules `mod` calls, for rule extraction."""
        parts = []
        for dep in sorted(module_deps.get(mod, set())):
            spec = load_spec(spec_json_path(modules_dir, dep)) or {}
            sigs = "; ".join(f"{i['name']}({', '.join(i.get('params', []))})" for i in spec.get("interface", []))
            rules = "\n".join(f"  - {r['text']}" for r in spec.get("rules", []))
            parts.append(f"- module `{dep}`: {sigs or '(no spec yet)'}\n{rules}".rstrip())
        return "\n".join(parts)

    @staticmethod
    def _dependency_note(
        mod: str, module_deps: dict[str, set], modules_dir: Path, sessions: list[dict[str, Any]],
        contracts: set[str] = frozenset(),
        stack: str = "python",
        merged_names: set[str] | None = None,
    ) -> str:
        """Tell the agent which migrated modules to reuse (and through which interface) instead of re-writing them.

        `contracts`: providers not migrated yet that this module is built against, from their approved spec.
        """
        deps = sorted(module_deps.get(mod, set()))
        if not deps:
            return ""
        merged = {s.get("module") for s in sessions if s.get("status") == "MERGED"} | (merged_names or set())
        lines = [f"This module depends on other legacy modules: {', '.join(deps)}."]
        for dep in deps:
            interface = (load_spec(spec_json_path(modules_dir, dep)) or {}).get("interface", [])
            if stack == "typescript":
                calls = "; ".join(f'import {{ {i["name"]} }} from "../{dep}/controller.ts" ({", ".join(i.get("params", []))})' for i in interface)
            elif stack in ("rust", "golang", "laravel"):
                calls = "; ".join(f"{dep}::{i['name']}({', '.join(i.get('params', []))})" for i in interface)
            else:
                calls = "; ".join(f"from {dep} import {i['name']}({', '.join(i.get('params', []))})" for i in interface)
            if dep in contracts:
                lines.append(
                    f"- `{dep}` is NOT migrated yet but its spec is approved: depend on it only through a port "
                    f"(an interface in this module with exactly these operations), inject it, and use a stub that "
                    f"follows the contract in this module's tests. It will be wired to the real `{dep}` later.\n"
                    + contract_text(modules_dir, dep))
            elif dep in merged:
                lines.append(f"- `{dep}` is already migrated in this directory: import and reuse it ({calls or 'see its package'}), do not re-implement it.")
            else:
                lines.append(f"- `{dep}` is NOT migrated yet: keep the dependency behind a small interface ({calls or 'as the legacy code uses it'}) so it can be wired later.")
        return "\n".join(lines)

    async def project_output(self, base_project: str, clone_folder_name: str) -> tuple[Path, str]:
        """The generated code lives inside its project: specs/<project>/output/<clone>/ (worktrees beside it)."""
        out_dir = (self.specs_dir / base_project / "output" / clone_folder_name).resolve()
        legacy = self.outputs_dir / clone_folder_name  # layout before projects owned their output
        if legacy.is_dir() and not out_dir.exists():
            out_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(legacy), str(out_dir))
            # Kept worktrees still point at the old path; their branches stay in the repo, so drop the folders.
            force_rmtree(self.outputs_dir / ".worktrees" / clone_folder_name)
            await git(out_dir, "worktree", "prune")
        return out_dir, f"specs/{base_project}/output/{clone_folder_name}"

    def _get_clone_folder_name(self, base_project: str, target_stack: str) -> str:
        clean_base = re.sub(r"(_clone|_laravel|_ts|_rust|_go|_golang|_fastapi|_spring|_dotnet|_refactored)$", "", base_project.strip().lower())
        if target_stack == "laravel":
            return f"{clean_base}_laravel"
        elif target_stack == "rust":
            return f"{clean_base}_rust"
        elif target_stack == "golang":
            return f"{clean_base}_go"
        elif target_stack == "fastapi":
            return f"{clean_base}_fastapi"
        elif target_stack == "spring":
            return f"{clean_base}_spring"
        elif target_stack == "dotnet":
            return f"{clean_base}_dotnet"
        elif target_stack == "typescript":
            return f"{clean_base}_ts"
        elif target_stack == "refactor":
            return f"{clean_base}_refactored"
        return f"{clean_base}_clone"

    async def finalize_production_build(
        self,
        project_name: str,
        target_stack: str = "laravel",
        event_queue: asyncio.Queue | None = None
    ) -> dict[str, Any]:
        """Generate migrations, seeders, configs, and runnable scripts for the product."""
        async def emit(channel: str, text: str, data: dict[str, Any] | None = None):
            if event_queue:
                await event_queue.put({"channel": channel, "text": text, "data": data or {}})

        clean_proj = re.sub(r"(_clone|_laravel|_ts|_refactored|_rust|_go|_fastapi|_spring|_dotnet)$", "", project_name)
        clean_proj = re.sub(r"[^a-z0-9_-]", "_", clean_proj.strip().lower()) or "pentamarket"
        clone_folder_name = self._get_clone_folder_name(clean_proj, target_stack)
        output_dir, out_rel = await self.project_output(clean_proj, clone_folder_name)
        output_dir.mkdir(parents=True, exist_ok=True)

        artifacts = []
        await emit("agy", f"📦 Đang đóng gói kiến trúc hoàn chỉnh cho {out_rel}/ ({target_stack.upper()})...")

        if target_stack == "rust":
            cargo_file = output_dir / "Cargo.toml"
            if not cargo_file.exists():
                cargo_file.write_text(f"""[package]
name = "{clean_proj}_service"
version = "0.1.0"
edition = "2021"

[dependencies]
axum = "0.7"
tokio = {{ version = "1.0", features = ["full"] }}
serde = {{ version = "1.0", features = ["derive"] }}
serde_json = "1.0"
uuid = {{ version = "1.0", features = ["v4", "serde"] }}
tracing = "0.1"
""", encoding="utf-8")
                artifacts.append("Cargo.toml")

            run_sh = output_dir / "run.sh"
            run_sh.write_text("""#!/usr/bin/env bash
echo "🚀 Khởi chạy Rust Axum Service..."
cargo run
""", encoding="utf-8")
            run_sh.chmod(0o755)
            artifacts.append("run.sh")

        elif target_stack == "laravel":
            mig_dir = output_dir / "database" / "migrations"
            mig_dir.mkdir(parents=True, exist_ok=True)
            mig_file = mig_dir / "2026_01_01_000001_create_domain_entities_table.php"
            if not mig_file.exists():
                mig_file.write_text("""<?php
use Illuminate\\Database\\Migrations\\Migration;
use Illuminate\\Database\\Schema\\Blueprint;
use Illuminate\\Support\\Facades\\Schema;

return new class extends Migration {
    public function up(): void {
        Schema::create('domain_entities', function (Blueprint $table) {
            $table->uuid('id')->primary();
            $table->string('name');
            $table->string('status')->default('active');
            $table->json('meta_data')->nullable();
            $table->timestamps();
        });
    }
    public function down(): void {
        Schema::dropIfExists('domain_entities');
    }
};
""", encoding="utf-8")
                artifacts.append("database/migrations/2026_01_01_000001_create_domain_entities_table.php")

            env_file = output_dir / ".env.example"
            env_file.write_text("""APP_NAME="Laravel 11 Production"
APP_ENV=production
APP_KEY=
APP_DEBUG=false
APP_URL=http://localhost:8000
DB_CONNECTION=sqlite
DB_DATABASE=database/database.sqlite
""", encoding="utf-8")
            artifacts.append(".env.example")

            run_sh = output_dir / "run.sh"
            run_sh.write_text("""#!/usr/bin/env bash
php artisan migrate --force
php artisan serve --port=8000
""", encoding="utf-8")
            run_sh.chmod(0o755)
            artifacts.append("run.sh")

        else:
            run_sh = output_dir / "run.sh"
            run_sh.write_text("""#!/usr/bin/env bash
echo "🚀 Khởi chạy dịch vụ..."
""", encoding="utf-8")
            run_sh.chmod(0o755)
            artifacts.append("run.sh")

        await emit("agy", f"🏆 Hoàn tất đóng gói! Đã tạo: {', '.join(artifacts)}")
        return {
            "status": "success",
            "message": f"Đã chốt và build hoàn tất sản phẩm thực tế vào {out_rel}/!",
            "artifacts_generated": artifacts
        }
