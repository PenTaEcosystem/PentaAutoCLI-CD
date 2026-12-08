"""
Stage 4: build one module with a real AI coding agent inside its own git worktree.

Per module:
  worktree on branch ai/<module>  ->  agent writes real files there  ->  Pre-CI gate
  FAIL -> feed gate diagnostics back to the agent (max MAX_FIX_ROUNDS)
  PASS -> commit + merge into the output repo's main branch, drop the worktree
  still FAIL -> commit WIP on the branch, keep the worktree: NEEDS_HUMAN_REVIEW
Nothing reaches main unless the gate passed, so reverting a module never touches the others.
"""

import asyncio
import json
import os
import shutil
import stat
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from engine.hooks.acceptance import entry_contract, run_suite, write_suite
from engine.hooks.pre_ci_gate import GateStatus, PreCIGateRunner
from engine.spec_generator.spec_store import load_spec, render_agent_brief_json

MAX_FIX_ROUNDS = 3
AGENT_TIMEOUT_S = 1800
MAX_FEEDBACK_CHARS = 6000  # Windows caps a command line at ~32K chars
MAX_PREVIEW_FILES = 20
GIT_IDENTITY = ["-c", "user.name=PentaAutoCLI", "-c", "user.email=pentaautocli@localhost"]
OUTPUT_GITIGNORE = [
    "__pycache__/", "*.pyc", ".pytest_cache/", ".pytest_tmp/", ".ruff_cache/",
    "target/", "node_modules/", "*.exe", ".biome/", "coverage/", "dist/", "*.tsbuildinfo",
]
OUTPUT_GITATTRIBUTES = "* text=auto eol=lf\n"
GATE_STACKS = {"python", "fastapi", "refactor", "typescript", "rust", "golang", "laravel"}

LineSink = Callable[[str], Awaitable[None]]


async def git(cwd: Path, *args: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git", *GIT_IDENTITY, *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    return proc.returncode, out.decode("utf-8", errors="replace").strip()


def force_rmtree(path: Path) -> None:
    """rmtree that also removes git's read-only object files on Windows."""
    def _clear_readonly(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if path.exists():
        shutil.rmtree(path, onerror=_clear_readonly)


async def ensure_output_repo(repo_dir: Path) -> None:
    """The migration output is its own git repo, so every module lands as a revertable merge."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    if not (repo_dir / ".git").exists():
        rc, out = await git(repo_dir, "init", "-b", "main")
        if rc:
            raise RuntimeError(f"git init failed: {out}")
    rc, _ = await git(repo_dir, "rev-parse", "--verify", "HEAD")
    if rc:
        _write_gitignore(repo_dir)
        await git(repo_dir, "add", "-A")
        rc, out = await git(repo_dir, "commit", "--allow-empty", "-m", "chore: init migration output")
        if rc:
            raise RuntimeError(f"initial commit failed: {out}")
    elif _write_gitignore(repo_dir):
        # Older output repos committed build caches: running main rewrites them (.pyc), leaving main dirty,
        # and the next module's merge was refused. Re-index so ignored files leave the index (kept on disk).
        await git(repo_dir, "rm", "-r", "-q", "--cached", ".")
        await git(repo_dir, "add", "-A")
        await git(repo_dir, "commit", "-m", "chore: stop tracking build caches")


def _write_gitignore(repo_dir: Path) -> bool:
    """Ensure build/test caches are ignored and LF line endings stay consistent across Windows/Linux."""
    changed = False
    path = repo_dir / ".gitignore"
    current = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    missing = [p for p in OUTPUT_GITIGNORE if p not in current]
    if missing:
        path.write_text("\n".join(current + missing) + "\n", encoding="utf-8", newline="\n")
        changed = True
    attr_path = repo_dir / ".gitattributes"
    if not attr_path.exists() or "eol=lf" not in attr_path.read_text(encoding="utf-8"):
        attr_path.write_text(OUTPUT_GITATTRIBUTES, encoding="utf-8", newline="\n")
        changed = True
    return changed


async def discard_worktree(repo_dir: Path, worktree: Path, branch: str) -> None:
    if worktree.exists():
        await git(repo_dir, "worktree", "remove", "--force", str(worktree))
        shutil.rmtree(worktree, ignore_errors=True)
    await git(repo_dir, "worktree", "prune")
    await git(repo_dir, "branch", "-D", branch)


PROMPT_FILE = "AGENT_PROMPT.md"
# A prompt rides on the agent's command line. Measured: Windows caps the whole line at 32,767 chars (WinError 206,
# raised as FileNotFoundError: it looked like "agent not found"); Linux caps one argument at 131,072 bytes, only
# ~43K chars of Japanese/Vietnamese text. Above this, the prompt goes to a file the agent reads, on every OS.
MAX_INLINE_PROMPT_BYTES = 20000


def spill_prompt(prompt: str, context_dir: Path) -> str:
    """The prompt itself when it fits a command line, else a one-line pointer to a read-only copy in context_dir."""
    if len(prompt.encode("utf-8")) <= MAX_INLINE_PROMPT_BYTES:
        return prompt
    path = context_dir / PROMPT_FILE
    path.write_text(prompt, encoding="utf-8")
    os.chmod(path, stat.S_IREAD)
    return (f"Your full task is too long for a command line. Read ALL of it from {path} (read-only) "
            "and follow every instruction in it exactly.")


def _prepare_readonly_context(
    context_dir: Path,
    spec_src: Path,
    slice_src: Path,
    spec_json_src: Path | None = None,
) -> tuple[Path, Path, list[str], dict[str, Any]]:
    """Keep only read-only spec/slice copies in context_dir; return any stray files written there.

    When an approved `<module>.spec.json` is supplied, renders a slim machine-readable `brief_<module>.json`
    instead of duplicating verbose Markdown into the coding agent's context window.
    """
    brief_name = f"brief_{spec_json_src.name[:-len('.spec.json')]}.json" if spec_json_src else spec_src.name
    allowed = {spec_src.name, brief_name, slice_src.name, PROMPT_FILE}
    stray = (
        [p.relative_to(context_dir).as_posix() for p in context_dir.rglob("*") if p.is_file() and p.name not in allowed]
        if context_dir.exists()
        else []
    )
    force_rmtree(context_dir)
    context_dir.mkdir(parents=True, exist_ok=True)
    legacy_md_bytes = spec_src.stat().st_size if spec_src.exists() else 0
    spec_data = load_spec(spec_json_src) if spec_json_src and spec_json_src.exists() else None
    if spec_data is not None:
        spec_copy = context_dir / brief_name
        brief_text = render_agent_brief_json(spec_data)
        spec_copy.write_text(brief_text, encoding="utf-8")
        brief_bytes = len(brief_text.encode("utf-8"))
    else:
        spec_copy = Path(shutil.copy2(spec_src, context_dir / spec_src.name))
        brief_bytes = spec_copy.stat().st_size
    slice_copy = Path(shutil.copy2(slice_src, context_dir / slice_src.name))
    for path in (spec_copy, slice_copy):
        os.chmod(path, stat.S_IREAD)
    saved_pct = round((1 - brief_bytes / legacy_md_bytes) * 100, 1) if legacy_md_bytes > 0 else 0.0
    stats = {
        "brief_file": spec_copy.name,
        "brief_bytes": brief_bytes,
        "legacy_md_bytes": legacy_md_bytes,
        "saved_pct": saved_pct,
    }
    return spec_copy, slice_copy, stray, stats


def _has_code_files(worktree: Path) -> bool:
    """True when the worktree holds generated/existing source files (not just repo dotfiles)."""
    return any(
        p.is_file() and p.name not in {".gitignore", ".gitattributes"} and ".git" not in p.parts
        for p in worktree.rglob("*")
    )


def _workbench_ts_packages(workspace_root: Path | None) -> list[str]:
    if not workspace_root:
        return []
    pkg = workspace_root / "package.json"
    if not pkg.is_file():
        return []
    try:
        data = json.loads(pkg.read_text(encoding="utf-8"))
        deps = data.get("dependencies") or {}
        return sorted(str(k) for k in deps) if isinstance(deps, dict) else []
    except (OSError, ValueError):
        return []


def build_prompt(
    module: str, stack_label: str, file_layout: str, spec_path: Path, slice_path: Path, feedback: str,
    has_acceptance: bool = False,
    dependency_note: str = "",
    stack: str = "python",
    worktree_dir: Path | None = None,
    context_dir: Path | None = None,
    custom_instructions: str = "",
    preinstalled_packages: Sequence[str] = (),
) -> str:
    cwd_hint = f" ({worktree_dir})" if worktree_dir else ""
    readonly_note = (
        f" Do NOT create or edit code/tests inside the read-only reference folder ({context_dir})."
        if context_dir
        else ""
    )
    prompt = (
        f"You are migrating the legacy module '{module}' to {stack_label}.\n"
        f"1. Read the approved spec (its business rules and plan are binding): {spec_path}\n"
        f"2. Read the legacy source slice (Repomix XML): {slice_path}\n"
        f"3. Write the complete, production-grade implementation as real files ONLY in the CURRENT working "
        f"directory{cwd_hint}.{readonly_note} Do not modify anything outside the current working directory.\n"
        f"Expected layout: {file_layout}\n"
        "The current working directory is the root of the whole migrated repository (other modules may live "
        "next to yours). Every path above is relative to it: create the files exactly at those paths, "
        f"including the `{module}/` sub-folder where the layout shows one.\n"
        "Rules: keep every business rule, validation and data relation from the legacy code; keep the "
        "domain meaning of Japanese or other non-English identifiers and comments; write real unit tests "
        "that exercise those rules; no placeholders, TODO stubs, unavailable errors, NotImplementedError, "
        "eval/exec, console.log or hardcoded secrets; do NOT create unsolicited Markdown files "
        "(README.md, NOTES.md, SUMMARY.md, etc. — Gate 0 blocks *.md files in the output repo)."
    )
    if stack == "typescript":
        pkg_hint = ", ".join(f"`{p}`" for p in preinstalled_packages) or "`markdown-it`, `markdown-it-link-attributes`"
        prompt += (
            f"\nTypeScript rules: keep `{module}/tsconfig.json` and `{module}/package.json` "
            '(`{"type": "module"}`) inside `' + f"{module}/` (never at repo root, so multiple modules never "
            "collide). Prefer Node built-ins (`node:test`, `node:assert/strict`, `node:readline`, etc.); "
            f"packages pre-installed in the workbench ({pkg_hint}) may be imported directly when required by "
            f"the spec/legacy code and listed in `{module}/package.json` `dependencies`. Do NOT run `npm install` "
            "or commit `node_modules`/`package-lock.json` (`tsc` and `@types/node` are already provided by the "
            "workbench). Use LF line endings. Never throw 'unavailable' stubs or leave spec rules unimplemented. "
            'Keep functions modular (cognitive complexity <= 15) and add `"types": ["node"]` in `tsconfig.json` '
            "compilerOptions. Unit tests must pass under `node --experimental-strip-types --test`."
        )
    if has_acceptance:
        prompt += (
            "\nImplement the spec's 'Public interface' exactly: the pipeline runs acceptance tests built from "
            "the spec examples against it. " + entry_contract(stack, module)
        )
    if dependency_note:
        prompt += "\n" + dependency_note
    if custom_instructions and custom_instructions.strip():
        prompt += "\nAdditional architectural instructions (binding):\n" + custom_instructions.strip()
    if feedback:
        target_note = f"Target worktree to edit in place: {worktree_dir}\n" if worktree_dir else ""
        prompt += (
            "\n\nVerification FAILED on the files currently in the target worktree.\n"
            + target_note
            + "Diagnose and fix the root cause directly inside the target worktree (never add placeholder "
            "stubs, suppress errors, or weaken checks):\n"
            + feedback[:MAX_FEEDBACK_CHARS]
        )
    return prompt


async def run_agent(agent_cmd: Sequence[str], prompt: str, cwd: Path, on_line: LineSink) -> int:
    proc = await asyncio.create_subprocess_exec(
        *agent_cmd, "-p", prompt,
        cwd=str(cwd),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    async def pump() -> None:
        assert proc.stdout is not None
        async for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                await on_line(line)

    try:
        await asyncio.wait_for(pump(), AGENT_TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        await on_line(f"[agent] timed out after {AGENT_TIMEOUT_S}s")
    return await proc.wait()


async def _changed_files(worktree: Path) -> list[str]:
    await git(worktree, "add", "-A")
    _, out = await git(worktree, "diff", "--cached", "--name-only")
    return [ln for ln in out.splitlines() if ln.strip()]


async def _worktree_patch(worktree: Path) -> str:
    await git(worktree, "add", "-A")
    _, patch = await git(worktree, "diff", "--cached", "--binary")
    return patch


def _preview(worktree: Path, files: list[str]) -> dict[str, str]:
    preview = {}
    for rel in files[:MAX_PREVIEW_FILES]:
        path = worktree / rel
        if path.is_file():
            preview[rel] = path.read_text(encoding="utf-8", errors="replace")[:20000]
    return preview


async def build_module(
    *,
    module: str,
    output_repo: Path,
    worktrees_root: Path,
    agents: Sequence[tuple[str, Sequence[str]]],  # (name, command before "-p <prompt>"), priority order
    spec_path: Path,
    slice_path: Path,
    stack: str,
    stack_label: str,
    file_layout: str,
    workspace_root: Path,
    on_line: LineSink,
    acceptance_cases: list[dict[str, Any]] | None = None,  # None: stack has no acceptance runner
    dependency_note: str = "",
    custom_instructions: str = "",
    retry_agents: Sequence[tuple[str, Sequence[str]]] | None = None,
    spec_json_path: Path | None = None,
    repo_lock: asyncio.Lock | None = None,
) -> dict[str, Any]:
    branch = f"ai/{module}"
    # Never name the worktree folder after the module: an agent standing in ".../zeikin/" reads
    # "zeikin/Cargo.toml" as "./Cargo.toml" (seen with Haiku), and pytest imported juchu as juchu.juchu.
    worktree = worktrees_root / f"wt-{module}"
    revert_cmd = (
        f'git -C "{output_repo}" worktree remove --force "{worktree}" && '
        f'git -C "{output_repo}" branch -D {branch}'
    )

    agent_used = None
    acceptance = None if acceptance_cases is not None else "SKIPPED: no acceptance runner for this stack"
    acceptance_results: dict[str, str] = {}  # spec case id (R2#1) -> passed / failed, from the latest run
    brief_stats: dict[str, Any] = {}

    def result(status: str, summary: str, files: list[str], attempts: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "status": status,
            "summary": summary,
            "agent": agent_used,
            "acceptance": acceptance,
            "acceptance_cases": acceptance_results,
            "branch": branch,
            "worktree": str(worktree) if status != "MERGED" else None,
            "revert_command": revert_cmd if status != "MERGED" else None,
            "changed_files": files,
            "attempts": attempts,
            "brief_stats": brief_stats,
        }

    for required in (spec_path, slice_path):
        if not required.exists():
            return result("MISSING_CONTEXT", f"Missing {required.name}: cannot brief the agent", [], [])

    lock = repo_lock or asyncio.Lock()
    worktrees_root.mkdir(parents=True, exist_ok=True)
    # The agent gets read-only copies: with write access to specs/ it could edit the approved spec it is graded on,
    # and naming it .readonly-context-* distinguishes it clearly from the wt-<module> target worktree.
    orig_spec_path, orig_slice_path = spec_path, slice_path
    context_dir = worktrees_root / f".readonly-context-{module}"
    spec_path, slice_path, _, brief_stats = _prepare_readonly_context(
        context_dir, orig_spec_path, orig_slice_path, spec_json_path
    )
    primary_agents = [(name, [*cmd, "--add-dir", str(context_dir)]) for name, cmd in agents]
    escalated_agents = (
        [(name, [*cmd, "--add-dir", str(context_dir)]) for name, cmd in retry_agents]
        if retry_agents
        else primary_agents
    )
    async with lock:
        await ensure_output_repo(output_repo)
        await discard_worktree(output_repo, worktree, branch)  # a re-run of a module starts clean
        rc, out = await git(output_repo, "worktree", "add", "-b", branch, str(worktree))
        if rc:
            force_rmtree(context_dir)
            raise RuntimeError(f"git worktree add failed: {out}")

    # Outside the worktree and the agent's --add-dir: the agent cannot read or edit the cases it is judged by.
    suite_dir = worktrees_root / f".acceptance-{module}"
    if acceptance_cases is not None:
        write_suite(suite_dir, module, acceptance_cases)

    gate = PreCIGateRunner(workspace_root=workspace_root)
    gate_stack = stack if stack in GATE_STACKS else "auto"
    feedback = ""
    files: list[str] = []
    attempts: list[dict[str, Any]] = []
    total = MAX_FIX_ROUNDS + 1

    try:
        for attempt in range(1, total + 1):
            spec_path, slice_path, _, brief_stats = _prepare_readonly_context(
                context_dir, orig_spec_path, orig_slice_path, spec_json_path
            )
            use_retry_tier = attempt >= 2 and retry_agents is not None
            active_agents = escalated_agents if use_retry_tier else primary_agents
            tier_label = "retry" if use_retry_tier else "primary"
            if use_retry_tier:
                await on_line(f"[agent] attempt {attempt}/{total} (escalated retry tier)")
            else:
                await on_line(f"[agent] attempt {attempt}/{total}")
            prompt = build_prompt(
                module, stack_label, file_layout, spec_path, slice_path, feedback,
                has_acceptance=bool(acceptance_cases), dependency_note=dependency_note, stack=stack,
                worktree_dir=worktree, context_dir=context_dir, custom_instructions=custom_instructions,
                preinstalled_packages=_workbench_ts_packages(workspace_root) if stack == "typescript" else (),
            )
            prompt = spill_prompt(prompt, context_dir)
            # Agents in priority order: the next one takes over when one is missing or dies without writing
            # anything (quota, rate limit, auth). Gate failures escalate tier rather than blindly switching vendors.
            agent_rc, agent_used = None, None
            for name, cmd in active_agents:
                before = await _worktree_patch(worktree)
                try:
                    agent_rc = await run_agent(cmd, prompt, worktree, on_line)
                except FileNotFoundError:
                    await on_line(f"[agent] {name} not found, trying next agent")
                    continue
                agent_used = name
                # Judge this run only: earlier attempts' files are still in the worktree.
                if agent_rc == 0 or await _worktree_patch(worktree) != before:
                    break
                await on_line(f"[agent] {name} exited {agent_rc} without writing files, trying next agent")
            if agent_used is None:
                return result("AGENT_MISSING", "No AI CLI found (claude / agy)", [], attempts)
            _, _, stray_in_context, _ = _prepare_readonly_context(
                context_dir, orig_spec_path, orig_slice_path, spec_json_path
            )
            files = await _changed_files(worktree)

            # No change is fine when source files already exist in the worktree (a re-run after a merge).
            # When the worktree still has zero source files, do not let acceptance_cases mask an empty write.
            if not files and not _has_code_files(worktree):
                stray_note = (
                    f" You wrote into '{context_dir}' ({', '.join(stray_in_context[:5])}) which is NOT verified or merged."
                    if stray_in_context
                    else ""
                )
                feedback = (
                    f"No module files were created inside target worktree '{worktree}'.{stray_note} "
                    f"Create every file in '{worktree}' (CURRENT working directory), never inside '{context_dir}'."
                )
                attempts.append({
                    "attempt": attempt, "agent": agent_used, "model_tier": tier_label,
                    "agent_rc": agent_rc, "gate": "NO_FILES",
                })
                await on_line("[gate] no files written by the agent")
                continue

            # Run safe formatting/import auto-fix before strict gate verification so whitespace/CRLF/import-order
            # diffs never waste AI self-healing rounds; re-stage afterward so formatted files enter the commit.
            report = await asyncio.to_thread(gate.run, worktree, gate_stack, True)
            files = await _changed_files(worktree)
            gate_2 = next(g for g in report.gates if g.gate_id == "gate_2")
            # A module with no compiler/test run is unverified, not passed.
            gate_ok = report.overall_status == "PASS" and gate_2.status == GateStatus.PASS
            acc_ok, acc_feedback = acceptance_cases is None, ""
            if gate_ok and acceptance_cases is not None:
                acc_ok, acc_feedback, acceptance, acceptance_results = await asyncio.to_thread(run_suite, suite_dir, worktree, stack, module)
            passed = gate_ok and acc_ok
            attempts.append({
                "attempt": attempt,
                "agent": agent_used,
                "model_tier": tier_label,
                "agent_rc": agent_rc,
                "gate": "PASS" if gate_ok else "FAIL",
                "acceptance": acceptance if gate_ok else "not run (gate failed)",
                "acceptance_cases": dict(acceptance_results) if gate_ok else {},
                "gate_report": report.model_dump(),
            })
            await on_line(
                f"[gate] attempt {attempt}/{total}: {'PASS' if gate_ok else 'FAIL'}"
                + (f" · [acceptance] {'PASS' if acc_ok else 'FAIL'}: {acceptance}" if gate_ok and acceptance_cases is not None else "")
            )

            if passed and not files:
                async with lock:
                    await discard_worktree(output_repo, worktree, branch)
                return result("MERGED", "No changes needed: the code on main already passes gate + spec acceptance", [], attempts)
            if passed:
                rc, out = await git(worktree, "commit", "-m", f"feat({module}): migrate to {stack_label}")
                if rc:
                    return result("NEEDS_HUMAN_REVIEW", f"commit failed: {out[-500:]}", files, attempts)
                async with lock:
                    rc, out = await git(output_repo, "merge", "--no-ff", "-m", f"merge: {module} ({stack_label})", branch)
                    if rc:
                        await git(output_repo, "merge", "--abort")
                        return result("NEEDS_HUMAN_REVIEW", f"merge conflict with main: {out[-500:]}", files, attempts)
                    preview = _preview(output_repo, files)
                    await discard_worktree(output_repo, worktree, branch)
                res = result("MERGED", f"Gate + spec acceptance PASS after {attempt} attempt(s); merged {len(files)} file(s)", files, attempts)
                res["preview"] = preview
                return res

            raw_feedback = acc_feedback if gate_ok else (report.failed_diagnostics_prompt or f"Gate 2 verified nothing: {gate_2.summary}")
            if stray_in_context:
                raw_feedback = (
                    f"CRITICAL: You modified '{context_dir}' ({', '.join(stray_in_context[:5])}), which is ignored and discarded. "
                    f"Apply edits ONLY inside '{worktree}'.\n{raw_feedback}"
                )
            feedback = raw_feedback
    finally:
        force_rmtree(context_dir)

    if files:
        await git(worktree, "commit", "-m", f"wip({module}): failed verification, needs human review")
    res = result("NEEDS_HUMAN_REVIEW", f"Verification still failing after {total} attempt(s)", files, attempts)
    res["preview"] = _preview(worktree, files)
    res["last_feedback"] = feedback[:MAX_FEEDBACK_CHARS]
    return res
