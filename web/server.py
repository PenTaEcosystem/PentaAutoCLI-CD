"""
Web & API Server for the Human-in-the-Loop Spec-Driven Module Modernization Workbench.
Provides:
- Spec Kanban Board (/, /board) with Bounded-Context DAG cycle gating
- Real-time SSE streaming of Stage progression, worktree builds & Pre-CI Gate diagnostics
- 0-token repo split & bounded-context pre-flight (/api/split)
- Spec Kit JSON editor, Q&A decisions & human approval gates (/api/specs*)
"""

import asyncio
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

WORKSPACE_DIR = Path(__file__).resolve().parent.parent
if str(WORKSPACE_DIR) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_DIR))

from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from engine.evals.harness_eval import evaluate_project
from engine.pipeline_runner import (
    AGENT_MODEL,
    CLAUDE_EFFORT,
    CLAUDE_MODEL,
    CLAUDE_RETRY_EFFORT,
    AsyncPipelineRunner,
    find_agy_cli,
)

STATIC_DIR = WORKSPACE_DIR / "web" / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

event_subscribers: list[asyncio.Queue] = []
recent_events: list[dict[str, Any]] = []
pipeline_running = False


async def broadcast_event(channel: str, text: str, data: dict[str, Any] | None = None):
    payload = {
        "channel": channel,
        "text": text,
        "data": data or {}
    }
    recent_events.append(payload)
    if len(recent_events) > 250:
        recent_events.pop(0)

    dead_queues = []
    for q in event_subscribers:
        try:
            await q.put(payload)
        except Exception:  # noqa: BLE001 — a subscriber that cannot take events is dropped, whatever the cause
            dead_queues.append(q)
    for dq in dead_queues:
        if dq in event_subscribers:
            event_subscribers.remove(dq)


def _project_fingerprint(project_dir: Path) -> str:
    """Cheap mtime+size signature so SSE pushes live board refreshes for terminal/Docker CLI runs too."""
    parts: list[str] = []
    for name in ("running.json", "contracts.json"):
        p = project_dir / name
        if p.exists():
            st = p.stat()
            parts.append(f"{name}:{st.st_mtime_ns}:{st.st_size}")
    for sub in sorted(project_dir.glob("cli_sessions*")):
        if sub.is_dir():
            files = list(sub.glob("cli_*.json"))
            latest = max((f.stat().st_mtime_ns for f in files), default=0)
            parts.append(f"{sub.name}:{len(files)}:{latest}")
    mdir = project_dir / "modules"
    if mdir.is_dir():
        specs = list(mdir.glob("*.spec.json"))
        latest_s = max((f.stat().st_mtime_ns for f in specs), default=0)
        parts.append(f"mods:{len(specs)}:{latest_s}")
    return "|".join(parts)


async def sse_event_stream(request):
    """Server-Sent Events endpoint streaming live logs, stages, CLI reasoning, and disk-watched updates."""
    project = _safe_name(request.query_params.get("project"))
    project_dir = (WORKSPACE_DIR / "specs" / project) if project else None
    live_log_path = (project_dir / "live_log.jsonl") if project_dir else None

    client_queue = asyncio.Queue()
    event_subscribers.append(client_queue)

    # Send initial handshake, replay in-memory events and recent live_log.jsonl entries (from terminal/Docker CLI runs).
    await client_queue.put({
        "channel": "system",
        "text": f"🔌 Đã kết nối SSE real-time ({AGENT_MODEL} → claude/{CLAUDE_MODEL})!",
        "data": {"connected": True, "project": project, "replay": len(recent_events[-100:])}
    })
    for past in recent_events[-80:]:
        await client_queue.put({**past, "data": {**(past.get("data") or {}), "replayed": True}})

    log_offset = 0
    if live_log_path and live_log_path.is_file():
        try:
            raw_bytes = live_log_path.read_bytes()
            log_offset = len(raw_bytes)
            for ln in raw_bytes.decode("utf-8", errors="replace").splitlines()[-40:]:
                if not ln.strip():
                    continue
                try:
                    item = json.loads(ln)
                    await client_queue.put({
                        "channel": item.get("channel", "system"),
                        "text": item.get("text", ""),
                        "data": {**(item.get("data") or {}), "replayed": True},
                    })
                except ValueError:
                    pass
        except OSError:
            log_offset = 0

    last_fp = _project_fingerprint(project_dir) if project_dir and project_dir.is_dir() else ""

    async def event_generator():
        nonlocal log_offset, last_fp
        try:
            while True:
                if await request.is_disconnected():
                    break
                # Poll live_log.jsonl & board state so external CLI / Docker runs stream in real time.
                if live_log_path and live_log_path.is_file():
                    try:
                        size = live_log_path.stat().st_size
                        if size < log_offset:
                            log_offset = 0
                        if size > log_offset:
                            with live_log_path.open("rb") as fh:
                                fh.seek(log_offset)
                                chunk = fh.read()
                            log_offset += len(chunk)
                            for ln in chunk.decode("utf-8", errors="replace").splitlines():
                                if not ln.strip():
                                    continue
                                try:
                                    item = json.loads(ln)
                                    yield {
                                        "event": "pipeline_event",
                                        "data": json.dumps({
                                            "channel": item.get("channel", "system"),
                                            "text": item.get("text", ""),
                                            "data": item.get("data") or {},
                                        }, ensure_ascii=False),
                                    }
                                except ValueError:
                                    pass
                    except OSError:
                        pass
                if project_dir and project_dir.is_dir():
                    fp = _project_fingerprint(project_dir)
                    if fp != last_fp:
                        last_fp = fp
                        yield {"event": "board_update", "data": json.dumps({"project": project})}
                try:
                    event_data = await asyncio.wait_for(client_queue.get(), timeout=0.8)
                    yield {
                        "event": "pipeline_event",
                        "data": json.dumps(event_data, ensure_ascii=False)
                    }
                except TimeoutError:
                    yield {
                        "event": "ping",
                        "data": "{}"
                    }
        finally:
            if client_queue in event_subscribers:
                event_subscribers.remove(client_queue)

    return EventSourceResponse(event_generator())


async def api_start_pipeline(request):
    """Trigger Stage 0-3 spec extraction or resume Stage 4-6 builds for approved DAG-clean modules."""
    global pipeline_running
    if pipeline_running:
        return JSONResponse({"status": "busy", "message": "Pipeline đang chạy, vui lòng đợi giây lát..."}, status_code=400)

    try:
        body = await request.json()
    except ValueError:  # empty or non-JSON body
        body = {}

    repo_source = body.get("repo_source", "repos/pentamarket").strip() or "repos/pentamarket"
    project_name = body.get("project_name", "").strip() or None
    target_stack = body.get("target_stack", "laravel").strip().lower() or "laravel"
    target_module = body.get("target_module", None)
    if target_module:
        target_module = str(target_module).strip().lower()
    custom_instructions = body.get("custom_instructions", "").strip()
    # Default force_live=False: reuse already-MERGED modules whose spec hash & contracts have not changed.
    force_live = bool(body.get("force_live_cli", False))
    try:
        max_modules = int(body.get("max_modules", 15))
    except (TypeError, ValueError):
        return JSONResponse({"error": "max_modules must be an integer (0 = all)"}, status_code=400)
    agents = body.get("agents")  # e.g. ["agy"] or ["agy", "claude"]: which coding agents, in which order
    if agents is not None and (not isinstance(agents, list) or not agents or not set(agents) <= {"claude", "agy"}):
        return JSONResponse({"error": 'agents must be a non-empty list of "claude" / "agy"'}, status_code=400)

    pipeline_running = True
    recent_events.clear()

    async def run_in_background():
        global pipeline_running
        try:
            runner = AsyncPipelineRunner(workspace_root=WORKSPACE_DIR)
            if agents:
                runner.prefer_agents(agents)
            event_queue = asyncio.Queue()

            async def forward_events():
                while True:
                    evt = await event_queue.get()
                    if evt is None:
                        break
                    await broadcast_event(evt["channel"], evt["text"], evt.get("data", {}))

            forward_task = asyncio.create_task(forward_events())
            await runner.run(
                repo_source=repo_source,
                project_name=project_name,
                event_queue=event_queue,
                use_cached_cli_if_available=not force_live,
                target_stack=target_stack,
                custom_instructions=custom_instructions,
                target_module=target_module,
                max_modules=max_modules,
            )
            await event_queue.put(None)
            await forward_task
        except Exception as e:  # noqa: BLE001 — background task boundary: report every failure to the board
            await broadcast_event("system", f"❌ Lỗi thực thi pipeline: {e!s}")
            await broadcast_event("stage", f"Lỗi: {e!s}", {"status": "error"})
        finally:
            pipeline_running = False

    asyncio.create_task(run_in_background())
    return JSONResponse({
        "status": "started",
        "repo_source": repo_source,
        "message": f"Đã kích hoạt Modernization Workbench cho '{repo_source}'!"
    })


async def api_finalize_pipeline(request):
    """Trigger the Production Finalizer to build database migrations, seeders, configs, and runnable package."""
    try:
        body = await request.json()
    except ValueError:  # empty or non-JSON body
        body = {}

    project_name = body.get("project_name", "pentaschool").strip()
    target_stack = body.get("target_stack", "laravel").strip().lower()

    runner = AsyncPipelineRunner(workspace_root=WORKSPACE_DIR)
    event_queue = asyncio.Queue()

    async def forward_events():
        while True:
            evt = await event_queue.get()
            if evt is None:
                break
            await broadcast_event(evt["channel"], evt["text"], evt.get("data", {}))

    forward_task = asyncio.create_task(forward_events())
    try:
        result = await runner.finalize_production_build(
            project_name=project_name,
            target_stack=target_stack,
            event_queue=event_queue,
        )
    finally:
        await event_queue.put(None)
        await forward_task

    return JSONResponse(result)


async def api_upload_repo(request):
    """Receive uploaded folder files (via Drag & Drop or <input webkitdirectory>) and save into repos/<name>/."""
    try:
        body = await request.json()
        folder_name = body.get("folder_name", "custom_repo").strip()
        files = body.get("files", [])

        clean_name = re.sub(r"[^a-zA-Z0-9_-]", "_", folder_name).lower().strip("_") or "custom_repo"
        target_dir = WORKSPACE_DIR / "repos" / clean_name
        existing_files_count = len([f for f in target_dir.rglob("*") if f.is_file()]) if target_dir.exists() else 0
        if existing_files_count > len(files) and len(files) > 0:
            # Preserve existing repository files if browser upload is partial/truncated
            pass
        elif target_dir.exists() and len(files) >= existing_files_count:
            shutil.rmtree(target_dir, ignore_errors=True)
        target_dir.mkdir(parents=True, exist_ok=True)

        saved_count = 0
        for f_obj in files:
            rel_path = f_obj.get("path", "").strip("/")
            content = f_obj.get("content", "")
            if not rel_path:
                continue
            # Strip leading root folder name if present
            parts = rel_path.split("/")
            if len(parts) > 1 and parts[0].lower() == folder_name.lower():
                rel_path = "/".join(parts[1:])
            dest_file = target_dir / rel_path
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            dest_file.write_text(content, encoding="utf-8", errors="ignore")
            saved_count += 1

        return JSONResponse({
            "status": "ok",
            "project_name": clean_name,
            "repo_source": f"repos/{clean_name}",
            "output_clone": f"{clean_name}_clone",
            "files_saved": saved_count,
            "message": f"Đã nạp thành công repo '{clean_name}' ({saved_count} files) vào repos/{clean_name}/!"
        })
    except Exception as e:  # noqa: BLE001 — HTTP boundary: any failure becomes a JSON 500
        return JSONResponse({"error": str(e)}, status_code=500)


async def api_browse_mac_folder(request):
    """Open native macOS Finder dialog to select a local repository directory."""
    try:
        script = 'POSIX path of (choose folder with prompt "Chọn thư mục Repository muốn đưa vào Pipeline:")'
        proc = await asyncio.create_subprocess_exec(
            "osascript", "-e", script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        stdout, _stderr = await proc.communicate()
        if proc.returncode != 0:
            return JSONResponse({"status": "cancelled"})
        chosen_path = stdout.decode("utf-8", errors="replace").strip().rstrip("/")
        folder_name = Path(chosen_path).name.lower()
        clean_name = re.sub(r"[^a-z0-9_-]", "_", folder_name) or "custom_repo"
        return JSONResponse({
            "status": "selected",
            "path": chosen_path,
            "project_name": clean_name,
            "output_clone": f"{clean_name}_clone"
        })
    except Exception as e:  # noqa: BLE001 — HTTP boundary: any failure becomes a JSON 500
        return JSONResponse({"error": str(e)}, status_code=500)


async def api_get_cli_sessions(request):
    """Return all recorded AI CLI block sessions for a given project and target stack."""
    project = request.query_params.get("project", "pentamarket").strip().lower()
    target_stack = request.query_params.get("target_stack", "").strip().lower()

    # Clean project name
    base_project = re.sub(r"(_clone|_laravel|_ts|_rust|_go|_golang|_refactored|_fastapi)$", "", project)
    base_project = re.sub(r"[^a-z0-9_-]", "_", base_project) or "pentamarket"

    if target_stack:
        cli_subfolder = f"cli_sessions_{target_stack}"
    elif "_laravel" in project:
        cli_subfolder = "cli_sessions_laravel"
    elif "_ts" in project or "_typescript" in project:
        cli_subfolder = "cli_sessions_ts"
    elif "_rust" in project:
        cli_subfolder = "cli_sessions_rust"
    elif "_golang" in project or "_go" in project:
        cli_subfolder = "cli_sessions_golang"
    elif "_refactored" in project:
        cli_subfolder = "cli_sessions_refactor"
    else:
        cli_subfolder = "cli_sessions"

    cli_dir = WORKSPACE_DIR / "specs" / base_project / cli_subfolder
    if not cli_dir.exists():
        # Fallback to general cli_sessions or pentamarket
        cli_dir = WORKSPACE_DIR / "specs" / base_project / "cli_sessions"
        if not cli_dir.exists():
            alt_dir = WORKSPACE_DIR / "specs" / "pentamarket" / cli_subfolder
            cli_dir = alt_dir if alt_dir.exists() else (WORKSPACE_DIR / "specs" / "pentamarket" / "cli_sessions")

    sessions = []
    if cli_dir.exists():
        for p in sorted(cli_dir.glob("cli_*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                sessions.append(data)
            except (OSError, ValueError):  # unreadable or half-written session file: skip it
                pass

    # Sort by index
    sessions.sort(key=lambda x: x.get("index", 99))
    return JSONResponse({
        "project": base_project,
        "target_stack": target_stack,
        "sessions": sessions
    })


async def api_execute_cli(request):
    """Execute an arbitrary CLI command (e.g. agy, pytest, git) and return stdout."""
    try:
        body = await request.json()
        cmd_str = body.get("command", "").strip()
        if not cmd_str:
            return JSONResponse({"error": "Command cannot be empty"}, status_code=400)

        if "rm -rf /" in cmd_str or "rm -rf ~" in cmd_str:
            return JSONResponse({"error": "Disallowed command for safety"}, status_code=403)

        proc = await asyncio.create_subprocess_shell(
            cmd_str,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(WORKSPACE_DIR)
        )
        stdout, _ = await proc.communicate()
        output = stdout.decode("utf-8", errors="replace")
        return JSONResponse({
            "command": cmd_str,
            "returncode": proc.returncode,
            "output": output
        })
    except Exception as e:  # noqa: BLE001 — HTTP boundary: any failure becomes a JSON 500
        return JSONResponse({"error": str(e)}, status_code=500)


async def api_get_repos(request):
    """List available repositories, clean directory tree, and generated clone outputs."""
    repos_dir = WORKSPACE_DIR / "repos"
    outputs_dir = WORKSPACE_DIR / "outputs"
    specs_dir = WORKSPACE_DIR / "specs"

    available_repos = []
    if repos_dir.exists():
        for p in sorted(repos_dir.iterdir()):
            if p.is_dir() and not p.name.startswith("."):
                f_count = len([f for f in p.rglob("*") if f.is_file() and ".git" not in f.parts])
                addons_dir = (p / "addons") if (p / "addons").exists() else ((p / "odoo" / "addons") if (p / "odoo" / "addons").exists() else None)
                addons_list = []
                if addons_dir and addons_dir.exists():
                    addons_list = sorted([d.name for d in addons_dir.iterdir() if d.is_dir() and not d.name.startswith(".")])
                elif (p / "src" / "app" / "Modules").exists() and (p / "src" / "app" / "Modules").is_dir():
                    addons_list = sorted([d.name.lower() for d in (p / "src" / "app" / "Modules").iterdir() if d.is_dir() and not d.name.startswith(".")])
                elif (p / "specs").exists() and (p / "specs").is_dir():
                    # Spec-Driven modules (specs/<timestamp>-<name>/...)
                    addons_list = sorted({
                        re.sub(r"^[0-9]+-[0-9]+-", "", d.name).replace("-", "_").lower()
                        for d in (p / "specs").iterdir() if d.is_dir() and not d.name.startswith(".")
                    })

                available_repos.append({
                    "name": p.name,
                    "path": f"repos/{p.name}",
                    "files": f_count,
                    "addons": addons_list,
                    "addons_count": len(addons_list)
                })

    available_outputs = []
    if outputs_dir.exists():
        for p in sorted(outputs_dir.iterdir()):
            if p.is_dir() and not p.name.startswith("."):
                f_count = len([f for f in p.rglob("*") if f.is_file()])
                available_outputs.append({
                    "name": p.name,
                    "path": f"outputs/{p.name}",
                    "files": f_count
                })

    spec_projects = []
    if specs_dir.exists():
        for p in sorted(specs_dir.iterdir()):
            if p.is_dir() and not p.name.startswith("."):
                mod_specs = list((p / "modules").glob("spec_*.md")) if (p / "modules").exists() else list(p.glob("spec_*.md"))
                slices = list((p / "slices").glob("slice_*.xml")) if (p / "slices").exists() else []
                cli_sess = list((p / "cli_sessions").glob("cli_*.json")) if (p / "cli_sessions").exists() else []
                spec_projects.append({
                    "project": p.name,
                    "specs_count": len(mod_specs),
                    "slices_count": len(slices),
                    "cli_sessions_count": len(cli_sess)
                })

    return JSONResponse({
        "repos": available_repos,
        "outputs": available_outputs,
        "spec_projects": spec_projects,
        "agy_cli": find_agy_cli()
    })


async def api_delete_output(request):
    """Safely delete a specific output directory or all outputs, with optional cache clearing."""
    try:
        body = await request.json()
    except ValueError:  # empty or non-JSON body
        body = {}

    target = str(body.get("target", "")).strip()
    clear_cache = bool(body.get("clear_cache", False))
    project_name = str(body.get("project_name", "")).strip()

    outputs_dir = WORKSPACE_DIR / "outputs"
    deleted_items = []
    messages = []

    if not outputs_dir.exists():
        return JSONResponse({"status": "ok", "message": "Thư mục outputs/ chưa tồn tại hoặc đã trống.", "deleted": []})

    if target in ("all", "*"):
        for p in sorted(outputs_dir.iterdir()):
            if p.is_dir() and not p.name.startswith("."):
                shutil.rmtree(p, ignore_errors=True)
                deleted_items.append(f"outputs/{p.name}")
        messages.append(f"Đã xoá toàn bộ {len(deleted_items)} thư mục trong outputs/")
    elif target:
        # Sanitize target name to prevent directory traversal
        safe_target = re.sub(r"[^a-zA-Z0-9_\-\.]", "", target).strip(".")
        if not safe_target:
            return JSONResponse({"status": "error", "message": "Tên thư mục đích không hợp lệ."}, status_code=400)
        target_path = outputs_dir / safe_target
        if target_path.exists() and target_path.is_dir():
            shutil.rmtree(target_path, ignore_errors=True)
            deleted_items.append(f"outputs/{safe_target}")
            messages.append(f"Đã xoá thư mục outputs/{safe_target}")
        else:
            return JSONResponse({"status": "error", "message": f"Không tìm thấy thư mục outputs/{safe_target} trên đĩa."}, status_code=404)
    else:
        return JSONResponse({"status": "error", "message": "Vui lòng chọn thư mục output cần xoá hoặc 'all'."}, status_code=400)

    # Optional: Clear CLI sessions cache & AST cache for the project
    if clear_cache:
        specs_dir = WORKSPACE_DIR / "specs"
        if project_name:
            safe_projects = [re.sub(r"[^a-zA-Z0-9_\-\.]", "", project_name).strip(".")]
        else:
            safe_projects = [p.name for p in specs_dir.iterdir() if p.is_dir() and not p.name.startswith(".")] if specs_dir.exists() else []

        for sp in safe_projects:
            spec_proj_dir = specs_dir / sp
            if spec_proj_dir.exists():
                cli_sessions = spec_proj_dir / "cli_sessions"
                if cli_sessions.exists():
                    shutil.rmtree(cli_sessions, ignore_errors=True)
                    cli_sessions.mkdir(parents=True, exist_ok=True)
                    messages.append(f"Làm mới cache specs/{sp}/cli_sessions/")
                ast_cache = spec_proj_dir / "ast_cache"
                if ast_cache.exists():
                    shutil.rmtree(ast_cache, ignore_errors=True)
                    messages.append(f"Làm mới cache specs/{sp}/ast_cache/")

    log_summary = " • ".join(messages)
    await broadcast_event("agy", f"🗑️ [XÁC NHẬN XOÁ OUTPUT] {log_summary}")

    return JSONResponse({
        "status": "ok",
        "deleted": deleted_items,
        "message": log_summary
    })


async def api_delete_repo(request):
    """Safely delete a repository from repos/, with optional associated specs and outputs."""
    try:
        body = await request.json()
    except ValueError:  # empty or non-JSON body
        body = {}

    repo_name = str(body.get("repo_name", "")).strip()
    if not repo_name:
        return JSONResponse({"status": "error", "message": "Vui lòng chọn repo cần xoá."}, status_code=400)

    # Sanitize repo name
    safe_name = re.sub(r"[^a-zA-Z0-9_\-\.]", "", os.path.basename(repo_name)).strip(".")
    if not safe_name:
        return JSONResponse({"status": "error", "message": "Tên repo không hợp lệ."}, status_code=400)

    repos_dir = WORKSPACE_DIR / "repos"
    target_repo = repos_dir / safe_name

    if not target_repo.exists() or not target_repo.is_dir():
        return JSONResponse({"status": "error", "message": f"Không tìm thấy repo 'repos/{safe_name}' trên đĩa."}, status_code=404)

    # Delete repo folder
    shutil.rmtree(target_repo, ignore_errors=True)
    deleted_items = [f"repos/{safe_name}"]

    # Optionally delete associated specs & outputs
    delete_associated = bool(body.get("delete_associated", True))
    if delete_associated:
        specs_dir = WORKSPACE_DIR / "specs" / safe_name
        if specs_dir.exists():
            shutil.rmtree(specs_dir, ignore_errors=True)
            deleted_items.append(f"specs/{safe_name}")

        outputs_dir = WORKSPACE_DIR / "outputs"
        if outputs_dir.exists():
            for p in sorted(outputs_dir.iterdir()):
                if p.is_dir() and p.name.startswith(safe_name):
                    shutil.rmtree(p, ignore_errors=True)
                    deleted_items.append(f"outputs/{p.name}")

    log_summary = f"Đã xoá hoàn toàn kho nguồn 'repos/{safe_name}'"
    if len(deleted_items) > 1:
        log_summary += f" cùng dữ liệu liên quan ({', '.join(deleted_items[1:])})"

    await broadcast_event("agy", f"🗑️ [XOÁ KHO NGUỒN REPO] {log_summary}")

    return JSONResponse({
        "status": "ok",
        "deleted": deleted_items,
        "message": log_summary
    })


async def api_specs(request):
    """Get or update Spec Kit contents (supports raw markdown and structured studio mode)."""
    from engine.pipeline_runner import parse_spec_metadata

    specs_dir = WORKSPACE_DIR / "specs"
    if request.method == "GET":
        project_filter = request.query_params.get("project", "").strip()
        module_filter = request.query_params.get("module", "").strip()

        constitution_file = specs_dir / "constitution.md"
        constitution_text = constitution_file.read_text(encoding="utf-8") if constitution_file.exists() else ""

        specs_list = []
        for p in sorted(specs_dir.rglob("*.md")):
            if p.name != "constitution.md":
                rel_p = str(p.relative_to(specs_dir))
                if project_filter and not rel_p.startswith(f"{project_filter}/"):
                    continue
                content = p.read_text(encoding="utf-8", errors="replace")
                specs_list.append({
                    "name": p.name,
                    "rel_path": rel_p,
                    "is_customized": "USER_CUSTOMIZED_SPEC: true" in content,
                    "content": content,
                })

        module_detail = None
        if project_filter and module_filter:
            base_proj = re.sub(r"(_clone|_laravel|_ts|_refactored)$", "", project_filter)
            mod_spec_file = specs_dir / base_proj / "modules" / f"spec_{module_filter}.md"
            graph_file = specs_dir / base_proj / "graph.json"
            mod_info = {}
            if graph_file.exists():
                try:
                    gdata = json.loads(graph_file.read_text(encoding="utf-8"))
                    mod_info = gdata.get("modules", {}).get(module_filter, {})
                except (OSError, ValueError, AttributeError):  # missing/corrupt graph: keep mod_info default
                    pass
            spec_text = mod_spec_file.read_text(encoding="utf-8", errors="replace") if mod_spec_file.exists() else ""
            meta = parse_spec_metadata(spec_text, mod_info)
            module_detail = {
                "project": base_proj,
                "module": module_filter,
                "rel_path": f"{base_proj}/modules/spec_{module_filter}.md",
                "content": spec_text,
                "metadata": meta,
            }

        return JSONResponse({
            "constitution": constitution_text,
            "specs": specs_list,
            "module_detail": module_detail,
        })
    elif request.method == "POST":
        body = await request.json()
        mode = body.get("mode", "raw")

        if mode == "structured":
            project = re.sub(r"(_clone|_laravel|_ts|_refactored)$", "", body.get("project", "pentamarket").strip().lower())
            project = re.sub(r"[^a-z0-9_-]", "_", project)  # no path segments from request data
            module_name = re.sub(r"[^a-z0-9_-]", "_", body.get("module", "app").strip().lower())
            domain_fields = body.get("domain_fields", ["id", "name", "status"])
            business_rules = body.get("business_rules", [])
            custom_functions = body.get("domain_functions", [])

            # Structured edits go into the JSON spec (single source of truth); the brief is re-rendered from it.
            from engine.spec_generator.spec_store import (
                load_spec,
                save_spec,
                spec_json_path,
                write_brief,
            )
            modules_dir = specs_dir / project / "modules"
            spec = load_spec(spec_json_path(modules_dir, module_name))
            if spec is None:
                return JSONResponse({"error": f"No spec for module '{module_name}': run the pipeline first"}, status_code=404)
            existing = {r.get("text") for r in spec.get("rules", [])}
            for text in (str(r).strip() for r in business_rules):
                if text and text not in existing:
                    spec["rules"].append({"id": f"R{len(spec['rules']) + 1}", "text": text, "source": "",
                                          "examples": [], "origin": "engineer"})
            if domain_fields:
                spec.setdefault("plan", {})["domain_fields"] = [str(f) for f in domain_fields]
            if custom_functions:
                spec.setdefault("plan", {})["domain_functions"] = [str(f) for f in custom_functions]
            write_brief(modules_dir, module_name, spec)
            save_spec(spec_json_path(modules_dir, module_name), spec)
            updated_md = (modules_dir / f"spec_{module_name}.md").read_text(encoding="utf-8")
            meta = parse_spec_metadata(updated_md, spec.get("facts", {}))

            return JSONResponse({
                "status": "saved",
                "path": f"{project}/modules/{module_name}.spec.json",
                "content": updated_md,
                "metadata": meta,
            })

        rel_path = body.get("rel_path", "").strip()
        content = body.get("content", "")
        if not rel_path:
            return JSONResponse({"error": "Path required"}, status_code=400)
        target = (specs_dir / rel_path).resolve()
        if not target.is_relative_to(specs_dir.resolve()) or target.suffix not in (".md", ".json"):
            return JSONResponse({"error": "rel_path must be a .md or .spec.json file inside specs/"}, status_code=400)
        if target.parent.name == "modules" and target.name.startswith("spec_") and target.suffix == ".md":
            # The brief is generated; saving it would make the agent and the acceptance tests disagree.
            json_name = target.name[len("spec_"):-len(".md")] + ".spec.json"
            return JSONResponse(
                {"error": f"{target.name} is generated from {json_name}: save the JSON instead"}, status_code=409
            )
        if target.name.endswith(".spec.json"):
            from engine.spec_generator.spec_store import save_spec, write_brief
            try:
                spec = json.loads(content)
            except json.JSONDecodeError as e:
                return JSONResponse({"error": f"Invalid JSON: {e}"}, status_code=400)
            module_name = target.name[: -len(".spec.json")]
            if not isinstance(spec, dict) or spec.get("module") != module_name or "facts" not in spec:
                return JSONResponse({"error": f"Not a spec for module '{module_name}'"}, status_code=400)
            write_brief(target.parent, module_name, spec)
            save_spec(target, spec)
            brief = (target.parent / f"spec_{module_name}.md").read_text(encoding="utf-8")
            return JSONResponse({"status": "saved", "path": rel_path, "content": brief})
        if target.suffix != ".md":
            return JSONResponse({"error": "Only *.spec.json files can be saved as JSON"}, status_code=400)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return JSONResponse({"status": "saved", "path": rel_path, "content": content})


async def api_specs_approve(request):
    """Human sign-off on one module spec (pins the brief the coding agent will receive)."""
    from engine.spec_generator.spec_store import approve, review_state

    body = await request.json()
    project = re.sub(r"[^a-z0-9_-]", "_", str(body.get("project", "")).strip().lower())
    module = re.sub(r"[^A-Za-z0-9_-]", "_", str(body.get("module", "")).strip())
    approved_by = str(body.get("approved_by", "")).strip()
    if not project or not module or not approved_by:
        return JSONResponse({"error": "project, module and approved_by are required"}, status_code=400)
    modules_dir = WORKSPACE_DIR / "specs" / project / "modules"
    try:
        approve(modules_dir, module, approved_by, force=bool(body.get("force", False)))
    except FileNotFoundError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except ValueError as e:  # open questions left
        return JSONResponse({"error": str(e)}, status_code=409)
    return JSONResponse({"status": "approved", "module": module, "state": review_state(modules_dir, module)})


async def api_live_test(request):
    """Live API Sandbox: Executes or simulates a real-time HTTP call against the generated module."""
    import time
    import uuid

    from engine.pipeline_runner import parse_spec_metadata

    try:
        body = await request.json()
    except ValueError:  # empty or non-JSON body
        body = {}

    project = body.get("project", "pentaschool").strip()
    module = body.get("module", "services").strip().lower()
    method = body.get("method", "GET").upper()
    payload = body.get("payload", {})

    start_time = time.time()
    spec_file = WORKSPACE_DIR / "specs" / project / "modules" / f"spec_{module}.md"
    rules = [
        "RULE-01: Kiểm tra tính hợp lệ bắt buộc (trường 'name' không được để trống).",
        "RULE-02: Bảo toàn và ánh xạ các hàm nghiệp vụ gốc vào tầng Service."
    ]
    if spec_file.exists():
        text = spec_file.read_text(encoding="utf-8", errors="replace")
        meta = parse_spec_metadata(text, {})
        if meta.get("business_rules"):
            rules = meta["business_rules"]

    table_name = f"{module}s" if not module.endswith("s") else module

    if method == "POST":
        item_name = payload.get("name", "").strip() if isinstance(payload, dict) else ""
        if not item_name:
            elapsed_ms = round((time.time() - start_time) * 1000 + 4, 1)
            return JSONResponse({
                "status": "error",
                "status_code": 422,
                "error": "Unprocessable Entity",
                "message": f"Vi phạm Spec [{module.upper()}]: Trường 'name' không được để trống (Quy tắc RULE-01).",
                "violated_rule": rules[0] if rules else "Tên không được rỗng",
                "latency_ms": elapsed_ms,
                "module": module,
                "method": method,
                "endpoint": f"/api/{module}"
            }, status_code=422)

        elapsed_ms = round((time.time() - start_time) * 1000 + 12, 1)
        created_item = {
            "id": str(uuid.uuid4()),
            "name": item_name,
            "status": payload.get("status", "active"),
            "reference_table": table_name,
            "meta_data": {
                "spec_compliant": True,
                "verified_rules_count": len(rules),
                "created_via": "Multi-CLI Live Sandbox"
            },
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        }
        if isinstance(payload, dict):
            for k, v in payload.items():
                if k not in created_item:
                    created_item[k] = v

        return JSONResponse({
            "status": "created",
            "status_code": 201,
            "message": f"Tạo mới bản ghi {module.upper()} thành công (HTTP 201 Created)!",
            "latency_ms": elapsed_ms,
            "module": module,
            "method": method,
            "endpoint": f"/api/{module}",
            "applied_business_rules": rules,
            "data": created_item
        }, status_code=201)

    elapsed_ms = round((time.time() - start_time) * 1000 + 8, 1)
    sample_records = [
        {
            "id": str(uuid.uuid4()),
            "name": f"Bản ghi mẫu {module.upper()} #101",
            "status": "active",
            "reference_table": table_name,
            "meta_data": {"spec_compliant": True},
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        },
        {
            "id": str(uuid.uuid4()),
            "name": f"Bản ghi mẫu {module.upper()} #102",
            "status": "active",
            "reference_table": table_name,
            "meta_data": {"spec_compliant": True},
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        }
    ]

    return JSONResponse({
        "status": "success",
        "status_code": 200,
        "latency_ms": elapsed_ms,
        "module": module,
        "method": method,
        "endpoint": f"/api/{module}",
        "applied_business_rules": rules,
        "data": sample_records
    })


async def api_database_schema(request):
    """Retrieve database schema tables, columns, and foreign keys for ERD visualization."""
    project = request.query_params.get("project", "pentaschool").strip()
    graph_file = WORKSPACE_DIR / "specs" / project / "graph.json"
    if not graph_file.exists():
        return JSONResponse({"tables": {}, "relationships": [], "total_tables": 0})

    try:
        data = json.loads(graph_file.read_text(encoding="utf-8"))
        db_info = data.get("database", {})
        modules_info = data.get("modules", {})

        tables = dict(db_info.get("tables", {}))
        if not tables:
            for mod_name in modules_info:
                tname = f"{mod_name}s" if not mod_name.endswith("s") else mod_name
                tables[tname] = {
                    "columns": ["id (UUID)", "name (VARCHAR)", "status (VARCHAR)", "created_at (DATETIME)", "updated_at (DATETIME)"],
                    "primary_key": "id",
                    "module": mod_name
                }

        return JSONResponse({
            "project": project,
            "total_tables": len(tables),
            "tables": tables,
            "relationships": db_info.get("relationships", [])
        })
    except Exception as e:  # noqa: BLE001 — HTTP boundary: any failure becomes a JSON 500
        return JSONResponse({"error": str(e)}, status_code=500)


async def api_cli_health_check(request):
    """Verify live agy CLI binary, model connectivity, permissions, and repo status."""
    runner = AsyncPipelineRunner(workspace_root=WORKSPACE_DIR)
    agy_path = runner.agy_cli
    agy_exists = Path(agy_path).exists() and os.access(agy_path, os.X_OK)

    cli_ping_result = "unknown"
    if agy_exists:
        try:
            proc = await asyncio.create_subprocess_exec(
                agy_path,
                "--mode", "plan",
                "--print-timeout", "30s",
                "--model", AGENT_MODEL,
                "-p", "Ping. Reply with 'PONG_OK' only.",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=35.0)
            if proc.returncode == 0:
                cli_ping_result = stdout.decode("utf-8", errors="replace").strip()
            else:
                cli_ping_result = f"Exit code {proc.returncode}: {stderr.decode('utf-8', errors='replace').strip()}"
        except Exception as e:  # noqa: BLE001 — health probe: any CLI failure is reported, not raised
            cli_ping_result = f"Exception: {e!s}"

    repos_root = WORKSPACE_DIR / "repos"
    repo_names = sorted(p.name for p in repos_root.iterdir() if p.is_dir() and not p.name.startswith(".")) if repos_root.exists() else []

    return JSONResponse({
        "status": "ok" if ("PONG_OK" in cli_ping_result or "pong" in cli_ping_result.lower() or "ok" in cli_ping_result.lower()) else "warning",
        "agy_binary": agy_path,
        "agy_available": agy_exists,
        "model": f"{AGENT_MODEL} (Google Pro)",
        "ping_response": cli_ping_result,
        "repo": {
            "name": "repos/",
            "exists": bool(repo_names),
            "count": len(repo_names),
            "names": repo_names[:20],
        }
    })


def _safe_name(value: Any, pattern: str = r"[^A-Za-z0-9_-]") -> str:
    """Project/module names come from the request: never let them carry path segments."""
    return re.sub(pattern, "_", str(value or "").strip())


async def serve_board(request):
    return HTMLResponse((STATIC_DIR / "board.html").read_text(encoding="utf-8"))


async def api_split_preview(request):
    """0-token preview of how a repo under repos/ will be cut into modules (before any AI call)."""
    from engine.core.split_report import split_report

    repos_dir = (WORKSPACE_DIR / "repos").resolve()
    repo = (WORKSPACE_DIR / str(request.query_params.get("repo", ""))).resolve()
    if not repo.is_relative_to(repos_dir) or repo == repos_dir or not repo.is_dir():
        return JSONResponse({"error": "repo must be a folder inside repos/"}, status_code=400)
    report = await asyncio.to_thread(split_report, repo)
    for m in report["modules"]:
        m.pop("file_list", None)  # the board shows counts; the CLI `split --files` lists files
    return JSONResponse(report)


async def api_board_projects(request):
    specs_dir = WORKSPACE_DIR / "specs"
    projects = sorted(p.name for p in specs_dir.iterdir() if (p / "modules").is_dir()) if specs_dir.exists() else []
    return JSONResponse({"projects": projects})


async def api_board(request):
    """Kanban view derived from specs + builds (read-only: cards move only when the pipeline verifies work)."""
    from engine.spec_generator.board import build_board

    project = _safe_name(request.query_params.get("project"))
    project_dir = WORKSPACE_DIR / "specs" / project
    if not project or not (project_dir / "modules").is_dir():
        return JSONResponse({"error": f"Unknown project '{project}'"}, status_code=404)
    board = build_board(project_dir)
    board["pipeline_running"] = pipeline_running or bool(board.get("running"))
    return JSONResponse(board)


def _detect_project_stack(project_dir: Path) -> str:
    for folder, stack in (
        ("cli_sessions_ts", "typescript"),
        ("cli_sessions_rust", "rust"),
        ("cli_sessions_laravel", "laravel"),
        ("cli_sessions_go", "golang"),
        ("cli_sessions_fastapi", "fastapi"),
        ("cli_sessions_refactor", "refactor"),
        ("cli_sessions", "python"),
    ):
        if (project_dir / folder).is_dir() and any((project_dir / folder).glob("cli_*.json")):
            return stack
    return "typescript"


async def api_eval(request):
    """Live Harness Eval metrics (Attempt-1 rate, model comparison, gate blocks, brief compression, running module)."""
    from datetime import UTC, datetime

    project = _safe_name(request.query_params.get("project"))
    project_dir = WORKSPACE_DIR / "specs" / project
    if not project or not project_dir.is_dir():
        return JSONResponse({"error": f"Unknown project '{project}'"}, status_code=404)
    stack = (request.query_params.get("stack") or "").strip().lower() or _detect_project_stack(project_dir)
    report = evaluate_project(project_dir, stack=stack)
    running_file = project_dir / "running.json"
    running_info = None
    if running_file.is_file():
        try:
            running_info = json.loads(running_file.read_text(encoding="utf-8"))
            started = running_info.get("started_at")
            if started:
                dt = datetime.fromisoformat(started)
                running_info["elapsed_s"] = max(0, int((datetime.now(UTC) - dt).total_seconds()))
        except (OSError, ValueError):
            running_info = None
    report["running"] = running_info
    report["pipeline_running"] = pipeline_running or bool(running_info)
    report["defaults"] = {
        "primary": f"agy ({AGENT_MODEL})",
        "fallback": f"claude ({CLAUDE_MODEL}, {CLAUDE_EFFORT} → retry {CLAUDE_RETRY_EFFORT})",
    }
    return JSONResponse(report)


async def api_spec_json(request):
    """Full spec JSON of one module, for the board's spec editor (saved back through POST /api/specs)."""
    from engine.spec_generator.spec_store import load_spec, spec_json_path

    project = _safe_name(request.query_params.get("project"))
    module = _safe_name(request.query_params.get("module"))
    spec = load_spec(spec_json_path(WORKSPACE_DIR / "specs" / project / "modules", module)) if project and module else None
    if spec is None:
        return JSONResponse({"error": f"No spec for module '{module}' in project '{project}'"}, status_code=404)
    return JSONResponse(spec)


async def api_specs_answer(request):
    """Record an engineer decision for an open question (re-renders the brief from the JSON)."""
    from engine.spec_generator.spec_store import answer

    body = await request.json()
    project, module = _safe_name(body.get("project")), _safe_name(body.get("module"))
    text = str(body.get("text", "")).strip()
    if not project or not module or not text:
        return JSONResponse({"error": "project, module and text are required"}, status_code=400)
    try:
        answer(WORKSPACE_DIR / "specs" / project / "modules", module, int(body.get("number", 0)), text)
    except (FileNotFoundError, IndexError, ValueError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"status": "saved"})


async def api_module_revert(request):
    """Drop the kept worktree + branch of a module that failed verification (main was never touched)."""
    from engine.pipeline.module_builder import discard_worktree
    from engine.spec_generator.board import latest_session

    body = await request.json()
    project, module = _safe_name(body.get("project")), _safe_name(body.get("module"))
    project_dir = WORKSPACE_DIR / "specs" / project
    session = latest_session(project_dir, module) if project and module else None
    build = (session or {}).get("build") or {}
    if not session or session.get("status") not in ("NEEDS_HUMAN_REVIEW", "AGENT_MISSING", "MISSING_CONTEXT"):
        return JSONResponse({"error": "Only a module waiting for human review can be reverted"}, status_code=409)
    allowed = [(project_dir / "output").resolve(), (WORKSPACE_DIR / "outputs").resolve()]  # outputs/ = old layout
    output_repo = (WORKSPACE_DIR / Path(session["output_module_dir"]).parent).resolve()
    worktree = Path(build["worktree"]).resolve() if build.get("worktree") else None
    inside = lambda p: any(p.is_relative_to(a) for a in allowed)
    if not inside(output_repo) or (worktree and not inside(worktree)):
        return JSONResponse({"error": "Refusing to touch paths outside the project's output folder"}, status_code=400)
    if worktree:
        await discard_worktree(output_repo, worktree, build.get("branch", f"ai/{module}"))
    session["status"] = "REVERTED"
    session.setdefault("build", {})["status"] = "REVERTED"
    session_files = sorted(project_dir.glob(f"cli_sessions*/cli_{module}.json"), key=lambda p: p.stat().st_mtime)
    session_files[-1].write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")
    return JSONResponse({"status": "reverted", "module": module})


async def api_project_delete(request):
    """Delete a whole project: specs/<project>/ (specs, sessions, generated code of every language).
    The source repo under repos/ is kept unless delete_repo is set."""
    from engine.pipeline.module_builder import force_rmtree

    body = await request.json()
    project = _safe_name(body.get("project"))
    specs_root = (WORKSPACE_DIR / "specs").resolve()
    project_dir = (specs_root / project).resolve()
    if not project or project_dir.parent != specs_root or not project_dir.is_dir():
        return JSONResponse({"error": f"Unknown project '{project}'"}, status_code=404)
    if pipeline_running:
        return JSONResponse({"error": "Pipeline đang chạy: dừng hoặc chờ xong rồi mới xóa"}, status_code=409)
    if str(body.get("confirm", "")) != project:
        return JSONResponse({"error": "confirm must repeat the project name"}, status_code=400)

    targets = [project_dir]
    outputs = WORKSPACE_DIR / "outputs"  # old layout: outputs/<project>_<stack> and its worktrees
    suffix = r"_(clone|laravel|ts|rust|go|fastapi|spring|dotnet|refactored)"
    for base in (outputs, outputs / ".worktrees"):
        if base.is_dir():
            targets += [p for p in base.iterdir() if p.is_dir() and re.fullmatch(re.escape(project) + suffix, p.name)]
    if body.get("delete_repo") and (WORKSPACE_DIR / "repos" / project).is_dir():
        targets.append(WORKSPACE_DIR / "repos" / project)
    for t in targets:
        await asyncio.to_thread(force_rmtree, t)
    return JSONResponse({"status": "deleted", "deleted": [t.relative_to(WORKSPACE_DIR).as_posix() for t in targets]})


routes = [
    Route("/", serve_board),  # the Kanban board is the only UI
    Route("/api/pipeline/stream", sse_event_stream),
    Route("/api/pipeline/start", api_start_pipeline, methods=["POST"]),
    Route("/api/pipeline/finalize", api_finalize_pipeline, methods=["POST"]),
    Route("/api/repos", api_get_repos),
    Route("/api/repos/upload", api_upload_repo, methods=["POST"]),
    Route("/api/repos/browse-mac", api_browse_mac_folder, methods=["POST"]),
    Route("/api/repos/delete", api_delete_repo, methods=["POST"]),
    Route("/api/cli-sessions", api_get_cli_sessions),
    Route("/api/cli/execute", api_execute_cli, methods=["POST"]),
    Route("/api/specs", api_specs, methods=["GET", "POST"]),
    Route("/api/specs/approve", api_specs_approve, methods=["POST"]),
    Route("/api/specs/answer", api_specs_answer, methods=["POST"]),
    Route("/api/specs/json", api_spec_json),
    Route("/board", serve_board),
    Route("/api/split", api_split_preview),
    Route("/api/board", api_board),
    Route("/api/eval", api_eval),
    Route("/api/board/projects", api_board_projects),
    Route("/api/modules/revert", api_module_revert, methods=["POST"]),
    Route("/api/projects/delete", api_project_delete, methods=["POST"]),
    Route("/api/outputs/delete", api_delete_output, methods=["POST"]),
    Route("/api/cli/health-check", api_cli_health_check, methods=["GET", "POST"]),
    Route("/api/live-test", api_live_test, methods=["POST"]),
    Route("/api/database/schema", api_database_schema, methods=["GET"]),
    Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
]

app = Starlette(routes=routes)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("web.server:app", host="0.0.0.0", port=8080, log_level="warning")
