#!/usr/bin/env python3
"""
PentaAutoCLI Workbench — Human-in-the-Loop Spec-Driven Module Modernization Runner
Turn bounded, DAG-clean legacy modules into verified target codebases:
  1. Static Split & DAG Check (0% token) -> verify clean bounded contexts
  2. Spec Extraction & Human Sign-Off    -> pin interface, rules & examples
  3. Isolated Git Worktree Generation    -> AI writes per-module on ai/<module>
  4. Pre-CI Gate + Spec Acceptance       -> merge to main only when checks pass

Usage Examples:
  # 1. Pre-flight check before spending any AI token (detect circular dependencies & file counts)
  python cli.py split --repo repos/demo_multi

  # 2. Extract specs (stops at WAITING_REVIEW for human approval)
  python cli.py run --repo repos/demo_multi --stack python

  # 3. Approve module specs and resume verified build
  python cli.py approve --project demo_multi --all --by engineer
  python cli.py run --repo repos/demo_multi --project demo_multi --stack python

  # 4. Incremental rebuild for a single module
  python cli.py run --repo repos/demo_multi --project demo_multi --module zeikin --stack python
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

# Add project root to path
WORKSPACE_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKSPACE_ROOT))

from engine.pipeline_runner import AsyncPipelineRunner


# ANSI Color Codes for Beautiful Terminal Output
class Colors:
    HEADER = '\033[95m'
    BLUE = '\033[94m'
    CYAN = '\033[96m'
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    BOLD = '\033[1m'
    DIM = '\033[2m'
    RESET = '\033[0m'


def print_banner(title: str, subtitle: str = ""):
    print(f"\n{Colors.BOLD}{Colors.CYAN}{'═' * 70}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.YELLOW}  🤖 {title}{Colors.RESET}")
    if subtitle:
        print(f"{Colors.DIM}     {subtitle}{Colors.RESET}")
    print(f"{Colors.BOLD}{Colors.CYAN}{'═' * 70}{Colors.RESET}\n")


async def run_pipeline_cli(
    repo_source: str,
    target_stack: str = "laravel",
    project_name: str = "",
    target_module: str = "",
    force_live_cli: bool = False,
    custom_instructions: str = "",
    max_modules: int = 15,
    agents: list | None = None,
    force_rescan: bool = False,
    max_parallel: int = 3,
):
    runner = AsyncPipelineRunner(workspace_root=WORKSPACE_ROOT)
    if agents:
        runner.prefer_agents(agents)
    event_queue = asyncio.Queue()

    # Worker to print events live to console with terminal styling
    async def log_consumer():
        while True:
            evt = await event_queue.get()
            if evt is None:
                break
            channel = evt.get("channel", "system")
            text = evt.get("text", "")
            data = evt.get("data", {})

            if channel == "stage":
                stg = data.get("stage_index", "")
                pct = data.get("percent", "")
                pct_str = f" [{pct}%]" if pct else ""
                print(f"{Colors.BOLD}{Colors.BLUE}📍 [STAGE {stg}]{pct_str} {text}{Colors.RESET}")
            elif channel == "cli_block":
                status = data.get("status", "")
                if status == "completed":
                    print(f"  {Colors.GREEN}✔ {text}{Colors.RESET}")
                elif status == "running":
                    print(f"  {Colors.YELLOW}⚡ {text}{Colors.RESET}")
                elif status == "reasoning":
                    print(f"  {Colors.CYAN}🧠 {text}{Colors.RESET}")
                else:
                    print(f"  {Colors.DIM}• {text}{Colors.RESET}")
            elif channel == "cli_reasoning":
                line = text.strip()
                if line:
                    print(f"    {Colors.DIM}│ {line[:110]}{'…' if len(line) > 110 else ''}{Colors.RESET}")
            elif channel == "pytest":
                if "PASS" in text or "✔" in text:
                    print(f"  {Colors.GREEN}{text}{Colors.RESET}")
                elif "FAIL" in text or "❌" in text:
                    print(f"  {Colors.RED}{text}{Colors.RESET}")
                else:
                    print(f"  {Colors.DIM}{text}{Colors.RESET}")
            elif channel == "scanner":
                print(f"  {Colors.CYAN}{text}{Colors.RESET}")
            elif channel == "speckit":
                print(f"  {Colors.YELLOW}{text}{Colors.RESET}")
            elif channel == "system":
                print(f"{Colors.BOLD}{Colors.YELLOW}{text}{Colors.RESET}")
            else:
                print(f"  {text}")

    consumer_task = asyncio.create_task(log_consumer())

    try:
        await runner.run(
            repo_source=repo_source,
            project_name=project_name or None,
            event_queue=event_queue,
            use_cached_cli_if_available=not force_live_cli,
            target_stack=target_stack,
            custom_instructions=custom_instructions,
            target_module=target_module or None,
            max_modules=max_modules,
            force_rescan=force_rescan,
            max_parallel=max_parallel,
        )
    finally:
        await event_queue.put(None)
        await consumer_task


def inspect_project(project: str):
    specs_dir = WORKSPACE_ROOT / "specs" / project
    graph_file = specs_dir / "graph.json"
    if not graph_file.exists():
        print(f"{Colors.RED}❌ Không tìm thấy đồ thị specs/{project}/graph.json. Hãy chạy pipeline trước!{Colors.RESET}")
        return

    import json

    from engine.core.module_splitter import bounded_context_summary
    from engine.spec_generator.spec_store import load_contracts

    data = json.loads(graph_file.read_text(encoding="utf-8"))
    summary = data.get("summary", {})
    modules = data.get("modules", {})
    tables = data.get("database", {}).get("tables", {})
    mod_names = sorted(modules.keys())
    contracts = load_contracts(specs_dir)
    bc = bounded_context_summary(
        mod_names,
        {m: (set(modules[m].get("dependencies", [])) & set(mod_names)) - contracts.get(m, set()) for m in mod_names},
    )

    print_banner(f"HỒ SƠ BOUNDED CONTEXT: {project.upper()}", "Phân tích tĩnh Tree-sitter, SQLGlot & Đồ thị DAG")
    print(f"{Colors.BOLD}Thống Kê Tổng Quan:{Colors.RESET}")
    print(f" • Tổng số Modules:   {Colors.YELLOW}{summary.get('total_modules', len(modules))}{Colors.RESET} ({len(bc['dag_clean_modules'])} sạch DAG, {len(bc['cyclic_modules'])} dính vòng)")
    print(f" • Tổng số Files:      {Colors.YELLOW}{summary.get('total_files', 0)}{Colors.RESET}")
    print(f" • Tổng số Functions:  {Colors.YELLOW}{summary.get('total_functions', 0)}{Colors.RESET}")
    print(f" • Tổng số Tables:     {Colors.YELLOW}{summary.get('total_tables', len(tables))}{Colors.RESET}\n")

    print(f"{Colors.BOLD}Danh Sách Modules Khám Phá Được:{Colors.RESET}")
    for idx, (m_name, m_info) in enumerate(modules.items(), 1):
        files_cnt = len(m_info.get("files", []))
        fns_cnt = len(m_info.get("functions", []))
        deps = ", ".join(m_info.get("dependencies", [])) or "None"
        peers = bc["cycle_peers"].get(m_name, [])
        dag_tag = f"{Colors.RED}[⛔ Vòng DAG: {','.join(peers)}]{Colors.RESET}" if peers else f"{Colors.GREEN}[DAG sạch]{Colors.RESET}"
        spec_path = specs_dir / "modules" / f"spec_{m_name}.md"
        is_custom = False
        if spec_path.exists():
            is_custom = "<!-- USER_CUSTOMIZED_SPEC: true -->" in spec_path.read_text(encoding="utf-8")
        status_tag = f"{Colors.YELLOW}[Custom Spec]{Colors.RESET}" if is_custom else f"{Colors.GREEN}[Auto Spec]{Colors.RESET}"
        print(f"  {idx:02d}. {Colors.BOLD}{m_name.upper():<20}{Colors.RESET} {dag_tag} {status_tag} {files_cnt:>3} files, {fns_cnt:>3} fns | Phụ thuộc: {deps}")


async def finalize_cli(project: str, stack: str = "laravel"):
    runner = AsyncPipelineRunner(workspace_root=WORKSPACE_ROOT)
    event_queue = asyncio.Queue()

    async def log_consumer():
        while True:
            evt = await event_queue.get()
            if evt is None:
                break
            channel = evt.get("channel", "system")
            text = evt.get("text", "")
            if channel == "system":
                print(f"{Colors.BOLD}{Colors.YELLOW}{text}{Colors.RESET}")
            elif channel == "pytest":
                print(f"  {Colors.GREEN}{text}{Colors.RESET}")
            else:
                print(f"  {text}")

    consumer_task = asyncio.create_task(log_consumer())
    try:
        res = await runner.finalize_production_build(project_name=project, target_stack=stack, event_queue=event_queue)
        print(f"\n{Colors.BOLD}{Colors.GREEN}✔ {res.get('message', 'Đã chốt sản phẩm thành công!')}{Colors.RESET}")
    finally:
        await event_queue.put(None)
        await consumer_task


def view_spec_cli(project: str, module: str):
    spec_path = WORKSPACE_ROOT / "specs" / project / "modules" / f"spec_{module}.md"
    if not spec_path.exists():
        print(f"{Colors.RED}❌ Không tìm thấy spec tại {spec_path}{Colors.RESET}")
        return
    print_banner(f"ĐẶC TẢ SPEC: {project.upper()} / {module.upper()}", str(spec_path))
    content = spec_path.read_text(encoding="utf-8")
    is_custom = "<!-- USER_CUSTOMIZED_SPEC: true -->" in content
    if is_custom:
        print(f"{Colors.YELLOW}🔒 [USER CUSTOMIZED SPEC] Bản đặc tả này được anh tinh chỉnh và bảo toàn vĩnh viễn!{Colors.RESET}\n")
    print(content[:3000] + ("\n... [Còn tiếp]" if len(content) > 3000 else ""))


def split_cli(repo: str, show_files: bool = False) -> int:
    """Pre-flight: how the repo will be cut into modules, before any AI token is spent."""
    from engine.core.split_report import split_report

    repo_dir = Path(repo) if Path(repo).is_absolute() else WORKSPACE_ROOT / repo
    if not repo_dir.is_dir():
        print(f"{Colors.RED}Không tìm thấy repo: {repo_dir}{Colors.RESET}")
        return 1
    r = split_report(repo_dir)
    skipped = sum(r["skipped"].values())
    print_banner("KIỂM TRA CHIA MODULE (0 token)", str(repo_dir))
    print(f"File trong repo: {r['files_total']} · vào module: {r['files_in_modules']} · bỏ qua có chủ đích: {skipped} {r['skipped']}")
    print(f"Không quét (có thể chứa luật, cần xem tay): {r['unscanned_by_type']}")
    print(f"Bảng dữ liệu nhận ra: {r['tables']} · số lần gọi AI để trích luật (ước tính): {r['extraction_calls_total']}")
    if r["dag_clean"]:
        print(f"{Colors.GREEN}Phạm vi Bounded Context (DAG): ✔ {len(r['dag_clean_modules'])}/{len(r['modules'])} module sạch vòng phụ thuộc (đủ điều kiện Stage 4){Colors.RESET}\n")
    else:
        groups = "; ".join(" ↔ ".join(g) for g in r["cycle_groups"])
        print(f"{Colors.RED}Phạm vi Bounded Context (DAG): ⛔ {len(r['cyclic_modules'])}/{len(r['modules'])} module dính vòng phụ thuộc ({groups}){Colors.RESET}")
        print(f"{Colors.YELLOW}  ↳ Bounded-Context Gate: chỉ xuất Spec cho cụm dính vòng; cần tách interface hoặc gộp cụm trước Stage 4.{Colors.RESET}\n")
    print(f"{'module':<32}{'đơn vị gốc':<22}{'file':>5}{'hàm':>6}{'bảng':>6}{'gọi AI':>8}  phụ thuộc / trạng thái DAG")
    for m in r["modules"]:
        dag_flag = f" ⛔vòngDAG({','.join(m['cycle_peers'][:3])})" if not m["dag_clean"] else " ✔DAG"
        flag = (" ⚠Louvain" if m["louvain_cut"] else " ⚠nhỏ" if m["module"] in r["tiny_modules"] else "") + dag_flag
        print(f"{m['module']:<32}{m['unit']:<22}{m['files']:>5}{m['functions']:>6}{m['tables']:>6}{m['extraction_calls']:>8}  {', '.join(m['deps'][:5])}{flag}")
        if show_files or m["louvain_cut"]:
            for f in m["file_list"]:
                print(f"{'':<6}- {f}")
    print(f"\n{Colors.BOLD}Module trộn nhiều đơn vị gốc:{Colors.RESET} {r['mixed_modules'] or 'không có ✔'}")
    print(f"{Colors.BOLD}Module nhỏ (≤2 file, cân nhắc gộp):{Colors.RESET} {r['tiny_modules'] or 'không có'}")
    for new, olds in r["merged_cycles"].items():
        print(f"{Colors.CYAN}Gộp vòng do chính bộ chia tạo ra: {', '.join(olds)} → {new}{Colors.RESET}")
    if r["dropped_dependencies"]:
        print(f"{Colors.YELLOW}Bỏ {len(r['dropped_dependencies'])} phụ thuộc đoán theo tên mà manifest/_inherit không chứng minh"
              f"{'' if show_files else ' (xem hết: --files)'}:{Colors.RESET}")
        for d in r["dropped_dependencies"][: None if show_files else 8]:
            print(f"{'':<6}- {d['from']} → {d['to']}: {d['reason']}")
    for cycle in sorted({c["cycle"] for c in r["cut_suggestions"]}):
        cuts = [c for c in r["cut_suggestions"] if c["cycle"] == cycle]
        print(f"{Colors.YELLOW}Vòng #{cycle}: cắt {len(cuts)} phụ thuộc ({sum(c['refs'] for c in cuts)} chỗ tham chiếu) là sạch DAG"
              f" — tách interface hoặc dời code dùng chung{'' if show_files else ' (xem hết: --files)'}:{Colors.RESET}")
        for c in cuts[: None if show_files else 8]:
            print(f"{'':<6}- {c['from']} → {c['to']} ({c['refs']} chỗ)")
    for d in r["dependency_check"]:
        if d["found_not_declared"] or d["declared_not_found"]:
            print(f"{Colors.YELLOW}Phụ thuộc {d['unit']}: manifest khai báo {d['declared']} · tìm thấy thêm {d['found_not_declared']} · thiếu {d['declared_not_found']}{Colors.RESET}")
    return 0


def approve_cli(project: str, modules: list, approve_all: bool, approved_by: str, force: bool = False) -> int:
    """Human sign-off on module specs; Stage 4 only builds approved modules."""
    from engine.spec_generator.spec_store import (
        approve,
        load_spec,
        open_questions,
        review_state,
        spec_json_path,
        uncovered_interfaces,
    )

    mdir = WORKSPACE_ROOT / "specs" / project / "modules"
    names = sorted(p.name[: -len(".spec.json")] for p in mdir.glob("*.spec.json")) if mdir.exists() else []
    if not names:
        print(f"{Colors.RED}Không có spec nào trong specs/{project}/modules/ (chạy pipeline trước).{Colors.RESET}")
        return 1
    unknown = [m for m in modules if m not in names]
    if unknown:
        print(f"{Colors.RED}Không có module: {', '.join(unknown)}. Có: {', '.join(names)}{Colors.RESET}")
        return 1
    for mod in (names if approve_all else modules):
        spec = load_spec(spec_json_path(mdir, mod)) or {}
        rules = spec.get("rules", [])
        unverified = [r["id"] for r in rules if not r.get("source_verified", True)]
        if not rules:
            print(f"{Colors.YELLOW}⚠ {mod}: spec chưa có luật nghiệp vụ nào.{Colors.RESET}")
        if unverified:
            print(f"{Colors.YELLOW}⚠ {mod}: trích dẫn chưa khớp nguồn: {', '.join(unverified)}{Colors.RESET}")
        uncovered = uncovered_interfaces(spec)
        if uncovered:
            print(
                f"{Colors.YELLOW}⚠ {mod}: các hàm interface chưa có ca acceptance nào (nguy cơ lọt stub): "
                f"{', '.join(uncovered)}{Colors.RESET}"
            )
        pending = open_questions(spec)
        try:
            approve(mdir, mod, approved_by, force=force)
        except ValueError:
            print(f"{Colors.RED}✘ {mod}: còn {len(pending)} câu hỏi chưa trả lời, chưa duyệt.{Colors.RESET}")
            for i, q in enumerate(spec.get("questions", []), 1):
                if q.get("question") in pending:
                    print(f"   #{i}: {q['question']}")
            print(f"   Trả lời: python cli.py answer --project {project} --module {mod} --q <số> --text \"...\" (hoặc approve --force)")
            continue
        note = f" — {len(pending)} câu hỏi để mở (--force)" if pending else ""
        print(f"{Colors.GREEN}✔ Đã duyệt {mod} (bởi {approved_by}){note}{Colors.RESET}")
    print("\nTrạng thái spec:")
    for mod in names:
        print(f"  {mod:<30} {review_state(mdir, mod)}")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="PentaAutoCLI Workbench — Human-in-the-Loop Spec-Driven Module Modernization Runner",
        formatter_class=argparse.RawTextHelpFormatter
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Subcommand: run
    run_parser = subparsers.add_parser("run", help="Run Spec-Driven Module Modernization pipeline (stops for human approval before Stage 4)")
    run_parser.add_argument("--repo", "-r", required=True, help="Path to source repository (e.g. repos/demo_multi)")
    run_parser.add_argument("--stack", "-s", default="python", choices=["python", "rust", "golang", "typescript", "laravel"], help="Target architecture stack (default: python)")
    run_parser.add_argument("--project", "-p", default="", help="Custom output project name")
    run_parser.add_argument("--module", "-m", default="", help="Single module or comma-separated batch (e.g. mod_a,mod_b)")
    run_parser.add_argument("--max-modules", type=int, default=15, help="Modules to process in auto mode, largest first (0 = all)")
    run_parser.add_argument("--force-rebuild", action="store_true", help="Rebuild modules even if already MERGED for the same spec")
    run_parser.add_argument("--force-rescan", action="store_true", help="Bypass Stage 1 graph.json cache and re-scan the entire repo")
    run_parser.add_argument("--parallel", type=int, default=3, help="Max concurrent isolated worktrees per DAG wave in Stage 4 (default: 3)")
    run_parser.add_argument("--mock", action="store_true", help="Deprecated alias: reuse already-MERGED modules (now the default)")
    run_parser.add_argument("--instruction", "-i", default="", help="Custom architectural instruction for AI CLI")
    run_parser.add_argument("--agent", "-a", action="append", choices=["claude", "agy"],
                            help="Use only these AI CLIs, in order (repeatable, e.g. -a agy). Default: agy → claude")

    # Subcommand: plan
    plan_parser = subparsers.add_parser("plan", help="Generate a 3-stage modernization plan & minimum-cut SCC suggestions (0 token)")
    plan_parser.add_argument("--project", "-p", required=True, help="Project name (e.g. chatwoot)")
    plan_parser.add_argument("--stack", "-s", default="typescript", help="Target stack for merged-status lookup")
    plan_parser.add_argument("--repo", "-r", default="", help="Optional source repo path for legacy test counting")
    plan_parser.add_argument("--json", action="store_true", help="Output plan as JSON")

    # Subcommand: shell
    shell_parser = subparsers.add_parser("shell", help="Generate deterministic Stage 3 App Shell & DDL Schema Registry (0 token)")
    shell_parser.add_argument("--project", "-p", required=True, help="Project name (e.g. chatwoot)")
    shell_parser.add_argument("--stack", "-s", default="typescript", choices=["typescript"], help="Target stack (currently typescript)")

    # Subcommand: inspect
    inspect_parser = subparsers.add_parser("inspect", help="Inspect discovered modules, bounded-context DAG status and AST graph")
    inspect_parser.add_argument("--project", "-p", required=True, help="Project name (e.g. demo_multi, odoo)")

    # Subcommand: finalize
    finalize_parser = subparsers.add_parser("finalize", help="Build workspace-level packaging artifacts (Configs, CI/Dockerfile)")
    finalize_parser.add_argument("--project", "-p", required=True, help="Project name (e.g. demo_multi, odoo)")
    finalize_parser.add_argument("--stack", "-s", default="python", choices=["python", "rust", "golang", "typescript", "laravel"], help="Target architecture stack")

    # Subcommand: spec
    spec_parser = subparsers.add_parser("spec", help="View or inspect a module's Spec Kit")
    spec_parser.add_argument("--project", "-p", required=True, help="Project name")
    spec_parser.add_argument("--module", "-m", required=True, help="Module name")

    # Subcommand: split
    split_parser = subparsers.add_parser("split", help="Pre-flight: review how a repo is cut into modules (0 token)")
    split_parser.add_argument("--repo", "-r", required=True, help="Path to the legacy repo (e.g. repos/odoo)")
    split_parser.add_argument("--files", action="store_true", help="List every file of every module")

    # Subcommand: approve
    approve_parser = subparsers.add_parser("approve", help="Approve module specs (human sign-off before AI writes code)")
    approve_parser.add_argument("--project", "-p", required=True, help="Project name")
    approve_parser.add_argument("--module", "-m", action="append", default=[], help="Module to approve (repeatable)")
    approve_parser.add_argument("--all", action="store_true", help="Approve every module spec of the project")
    approve_parser.add_argument("--force", action="store_true", help="Approve even with unanswered questions (recorded)")
    approve_parser.add_argument("--by", default=os.environ.get("USERNAME") or os.environ.get("USER") or "engineer", help="Approver name recorded in the spec")

    # Subcommand: answer
    answer_parser = subparsers.add_parser("answer", help="Answer an open question of a module spec (becomes a binding decision)")
    answer_parser.add_argument("--project", "-p", required=True, help="Project name")
    answer_parser.add_argument("--module", "-m", required=True, help="Module name")
    answer_parser.add_argument("--q", type=int, required=True, help="Question number (1-based, as listed by approve)")
    answer_parser.add_argument("--text", required=True, help="The decision")

    # Subcommand: contract
    contract_parser = subparsers.add_parser(
        "contract", help="Cut a real dependency cycle: let a module be built against another module's approved spec")
    contract_parser.add_argument("--project", "-p", required=True, help="Project name")
    contract_parser.add_argument("--from", dest="consumer", help="Module that uses the other one (consumer)")
    contract_parser.add_argument("--to", dest="provider", help="Module it may use under contract (provider)")
    contract_parser.add_argument("--suggested", action="store_true",
                                 help="Accept the cut suggestions of the last scan (specs/<project>/graph.json)")
    contract_parser.add_argument("--cycle", type=int, default=0, help="With --suggested: only this cycle number")
    contract_parser.add_argument("--by", default=os.environ.get("USERNAME") or os.environ.get("USER") or "engineer",
                                 help="Engineer name recorded with the contract")

    args = parser.parse_args()

    if args.command == "shell":
        from engine.pipeline.app_shell_generator import generate_typescript_app_shell
        proj_dir = WORKSPACE_ROOT / "specs" / args.project
        out_dir = proj_dir / "output" / f"{args.project}_ts"
        info = generate_typescript_app_shell(proj_dir, out_dir, stack=args.stack)
        print(
            f"{Colors.GREEN}✔ Đã sinh Stage 3 App Shell tại {info['shell_dir']}: "
            f"{info['ddl_tables']} bảng DDL, {info['merged_modules']} module đã nối dây ({len(info['files'])} file).{Colors.RESET}"
        )
        sys.exit(0)
    if args.command == "plan":
        from engine.pipeline.stage_planner import format_stage_plan, plan_stages
        proj_dir = WORKSPACE_ROOT / "specs" / args.project
        repo_dir = (
            (Path(args.repo) if Path(args.repo).is_absolute() else WORKSPACE_ROOT / args.repo)
            if args.repo
            else (WORKSPACE_ROOT / "repos" / args.project)
        )
        plan = plan_stages(proj_dir, repo_dir=repo_dir if repo_dir.is_dir() else None, stack=args.stack)
        if args.json:
            print(json.dumps(plan, indent=2, ensure_ascii=False))
        else:
            print(format_stage_plan(plan))
        sys.exit(0)
    if args.command == "contract":
        from engine.spec_generator.spec_store import add_contracts, load_contracts
        root = WORKSPACE_ROOT / "specs" / args.project
        if args.suggested:
            graph_file = root / "graph.json"
            if not graph_file.exists():
                parser.error(f"contract --suggested: chưa có {graph_file}, chạy `cli.py run` (Stage 0-3) trước")
            cuts = json.loads(graph_file.read_text(encoding="utf-8")).get("cut_suggestions", [])
            pairs = [(c["from"], c["to"]) for c in cuts if not args.cycle or c["cycle"] == args.cycle]
        elif args.consumer and args.provider:
            pairs = [(args.consumer, args.provider)]
        else:
            parser.error("contract: cần --from <module> --to <module>, hoặc --suggested")
        added = add_contracts(root, pairs, args.by)
        total = sum(len(v) for v in load_contracts(root).values())
        print(f"{Colors.GREEN}✔ Ghi {added} hợp đồng mới ({total} tổng) vào {root / 'contracts.json'}.{Colors.RESET}")
        print("  Module bên dùng được build khi spec bên cung cấp đã duyệt; tự build lại với code thật khi bên cung cấp merge.")
        sys.exit(0)
    if args.command == "run":
        target_label = args.module.upper() if args.module else "TOÀN BỘ HỆ THỐNG"
        print_banner(
            f"KÍCH HOẠT MULTI-CLI PIPELINE [{args.stack.upper()}]",
            f"Nguồn: {args.repo} ➔ Mục tiêu: {target_label}"
        )
        asyncio.run(
            run_pipeline_cli(
                repo_source=args.repo,
                target_stack=args.stack,
                project_name=args.project,
                target_module=args.module,
                max_modules=args.max_modules,
                force_live_cli=args.force_rebuild and not args.mock,
                custom_instructions=args.instruction,
                agents=args.agent,
                force_rescan=args.force_rescan,
                max_parallel=args.parallel,
            )
        )
    elif args.command == "inspect":
        inspect_project(args.project)
    elif args.command == "finalize":
        print_banner(f"CHỐT KIẾN TRÚC & BUILD SẢN PHẨM THẬT [{args.stack.upper()}]", f"Dự án: {args.project}")
        asyncio.run(finalize_cli(project=args.project, stack=args.stack))
    elif args.command == "spec":
        view_spec_cli(project=args.project, module=args.module)
    elif args.command == "split":
        sys.exit(split_cli(args.repo, args.files))
    elif args.command == "approve":
        if not args.module and not args.all:
            parser.error("approve: cần --module <tên> hoặc --all")
        sys.exit(approve_cli(args.project, args.module, args.all, args.by, force=args.force))
    elif args.command == "answer":
        from engine.spec_generator.spec_store import answer, open_questions
        mdir = WORKSPACE_ROOT / "specs" / args.project / "modules"
        try:
            spec = answer(mdir, args.module, args.q, args.text)
        except (FileNotFoundError, IndexError) as e:
            print(f"{Colors.RED}{e}{Colors.RESET}")
            sys.exit(1)
        print(f"{Colors.GREEN}✔ Đã ghi quyết định #{args.q} cho {args.module}. Còn {len(open_questions(spec))} câu hỏi mở.{Colors.RESET}")


if __name__ == "__main__":
    # Piped/redirected output on Windows falls back to the ANSI code page (e.g. cp1258) and block-buffers 4KB.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    main()
