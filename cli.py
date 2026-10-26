#!/usr/bin/env python3
"""
Autonomous Multi-CLI Modernization Runner (Headless Terminal Interface)
Run full end-to-end legacy-to-modern architecture migration purely via CLI.

Usage Examples:
  # 1. Run full pipeline for pentaschool into Laravel 11
  python cli.py run --repo repos/pentaschool --stack laravel

  # 2. Run full pipeline for odoo (50k files monorepo)
  python cli.py run --repo repos/odoo --stack laravel

  # 3. Incremental rerun for a single module in 1.5 seconds
  python cli.py run --repo repos/pentaschool --module students --stack laravel

  # 4. List discovered modules and tables
  python cli.py inspect --project pentaschool
"""

import argparse
import asyncio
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
):
    runner = AsyncPipelineRunner(workspace_root=WORKSPACE_ROOT)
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
    data = json.loads(graph_file.read_text(encoding="utf-8"))
    summary = data.get("summary", {})
    modules = data.get("modules", {})
    tables = data.get("database", {}).get("tables", {})

    print_banner(f"HỒ SƠ KIẾN TRÚC: {project.upper()}", f"Tổng hợp từ AST Tree-sitter & SQLGlot")
    print(f"{Colors.BOLD}Thống Kê Tổng Quan:{Colors.RESET}")
    print(f" • Tổng số Modules:   {Colors.YELLOW}{summary.get('total_modules', len(modules))}{Colors.RESET}")
    print(f" • Tổng số Files:      {Colors.YELLOW}{summary.get('total_files', 0)}{Colors.RESET}")
    print(f" • Tổng số Functions:  {Colors.YELLOW}{summary.get('total_functions', 0)}{Colors.RESET}")
    print(f" • Tổng số Tables:     {Colors.YELLOW}{summary.get('total_tables', len(tables))}{Colors.RESET}\n")

    print(f"{Colors.BOLD}Danh Sách Modules Khám Phá Được:{Colors.RESET}")
    for idx, (m_name, m_info) in enumerate(modules.items(), 1):
        files_cnt = len(m_info.get("files", []))
        fns_cnt = len(m_info.get("functions", []))
        deps = ", ".join(m_info.get("dependencies", [])) or "None"
        spec_path = specs_dir / "modules" / f"spec_{m_name}.md"
        is_custom = False
        if spec_path.exists():
            is_custom = "<!-- USER_CUSTOMIZED_SPEC: true -->" in spec_path.read_text(encoding="utf-8")
        status_tag = f"{Colors.YELLOW}[Custom Spec]{Colors.RESET}" if is_custom else f"{Colors.GREEN}[Auto Spec]{Colors.RESET}"
        print(f"  {idx:02d}. {Colors.BOLD}{m_name.upper():<20}{Colors.RESET} {status_tag} {files_cnt:>3} files, {fns_cnt:>3} fns | Phụ thuộc: {deps}")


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


def main():
    parser = argparse.ArgumentParser(
        description="Autonomous Multi-CLI Modernization Runner (Headless Terminal Interface)",
        formatter_class=argparse.RawTextHelpFormatter
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Subcommand: run
    run_parser = subparsers.add_parser("run", help="Run full modernization pipeline via CLI")
    run_parser.add_argument("--repo", "-r", required=True, help="Path to source repository (e.g. repos/pentaschool)")
    run_parser.add_argument("--stack", "-s", default="laravel", choices=["laravel", "typescript", "python"], help="Target architecture stack (default: laravel)")
    run_parser.add_argument("--project", "-p", default="", help="Custom output project name")
    run_parser.add_argument("--module", "-m", default="", help="Rerun only a single module incrementally")
    run_parser.add_argument("--mock", action="store_true", help="Run fast mock simulation instead of live AI CLI")
    run_parser.add_argument("--instruction", "-i", default="", help="Custom architectural instruction for AI CLI")

    # Subcommand: inspect
    inspect_parser = subparsers.add_parser("inspect", help="Inspect discovered modules and AST graph")
    inspect_parser.add_argument("--project", "-p", required=True, help="Project name (e.g. pentaschool, odoo, pentamarket)")

    # Subcommand: finalize
    finalize_parser = subparsers.add_parser("finalize", help="Build deep production artifacts (Migrations, Configs, Seeders)")
    finalize_parser.add_argument("--project", "-p", required=True, help="Project name (e.g. pentaschool, odoo, pentamarket)")
    finalize_parser.add_argument("--stack", "-s", default="laravel", choices=["laravel", "typescript", "python"], help="Target architecture stack")

    # Subcommand: spec
    spec_parser = subparsers.add_parser("spec", help="View or inspect a module's Spec Kit")
    spec_parser.add_argument("--project", "-p", required=True, help="Project name")
    spec_parser.add_argument("--module", "-m", required=True, help="Module name")

    args = parser.parse_args()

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
                force_live_cli=not args.mock,
                custom_instructions=args.instruction,
            )
        )
    elif args.command == "inspect":
        inspect_project(args.project)
    elif args.command == "finalize":
        print_banner(f"CHỐT KIẾN TRÚC & BUILD SẢN PHẨM THẬT [{args.stack.upper()}]", f"Dự án: {args.project}")
        asyncio.run(finalize_cli(project=args.project, stack=args.stack))
    elif args.command == "spec":
        view_spec_cli(project=args.project, module=args.module)


if __name__ == "__main__":
    main()
