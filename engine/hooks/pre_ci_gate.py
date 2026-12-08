"""
Pre-CI/CD Production AI Quality Gate Engine.

Orchestrates deterministic local gates before code is allowed to commit or hit CI/CD:
- Gate 0: Secret scanning, parameterized SQLGlot validation, ast-grep policy guard
- Gate 1: Biome v2 (Format + Type-Aware Lint + GritQL architectural plugins)
- Gate 2: Polyglot compiler, linter, and real test suite execution
- Gate 3: Behavior Parity hook readiness (REA Evidence verification)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field
from rich.console import Console
from rich.table import Table

try:
    from engine.hooks.validate_sql import extract_sql_literals, sql_parse_error
    from engine.hooks.validate_syntax import validate_module_syntax
except ImportError:
    try:
        from hooks.validate_sql import extract_sql_literals, sql_parse_error
        from hooks.validate_syntax import validate_module_syntax
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from validate_sql import extract_sql_literals, sql_parse_error
        from validate_syntax import validate_module_syntax


BIOME_EXTENSIONS = {
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".json",
    ".jsonc",
    ".css",
    ".graphql",
    ".gql",
}

IGNORED_DIR_NAMES = {
    ".git",
    ".pytest_cache",
    ".pytest_tmp",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "target",
    "venv",
}

ROOT_SELF_IGNORED_PREFIXES = (
    "gates/fixtures",
    "outputs",
    "repos",
    "specs",
)

BINARY_EXTENSIONS = {
    ".class",
    ".db",
    ".dll",
    ".exe",
    ".gif",
    ".ico",
    ".jar",
    ".jpeg",
    ".jpg",
    ".lock",
    ".node",
    ".pdf",
    ".png",
    ".pyc",
    ".so",
    ".sqlite",
    ".wasm",
    ".webp",
    ".woff",
    ".woff2",
    ".zip",
}

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b")),
    ("private-key-header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "hardcoded-credential",
        re.compile(
            r"""(?i)\b(?:api_key|apikey|secret_key|client_secret|access_token|auth_token|private_key)\b\s*[:=]\s*["'][A-Za-z0-9_\-./+=]{16,}["']"""
        ),
    ),
)

_CODE_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py", ".rs", ".go", ".php"}

_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|specs?)/|(?:^|/)(?:test_[^/]+|[^/]+(?:\.test|\.spec|_test)\.[A-Za-z0-9]+)$",
    re.IGNORECASE,
)

STUB_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "unimplemented-stub",
        re.compile(
            r"""(?i)(?:throw\s+new\s+\w*Error\s*\([^)]*(?:not\s+implemented|unavailable|todo\b|placeholder|stub)|raise\s+NotImplementedError\b|\b(?:todo|unimplemented)!\s*\(|panic\s*\(\s*["'][^"']*(?:not\s+implemented|todo\b))"""
        ),
    ),
    (
        "unavailable-stub-constant",
        re.compile(
            r"""(?i)\b(?:RENDERER_BLOCKED|STUB_ERROR|NOT_IMPLEMENTED_MSG)\b\s*=\s*["'][^"']*(?:unavailable|not\s+installed|not\s+implemented)"""
        ),
    ),
)

# Variables git exports to hooks that pin every nested git call to the outer repository.
_GIT_REPO_ENV = {
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX",
}
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class GateStatus(str, Enum):
    """Execution status of an individual quality gate."""

    PASS = "PASS"
    FAIL = "FAIL"
    SKIPPED_NO_FILES = "SKIPPED_NO_FILES"
    SKIPPED_TOOL_MISSING = "SKIPPED_TOOL_MISSING"


class DiagnosticItem(BaseModel):
    """Single actionable diagnostic produced by a quality gate."""

    file: str
    line: int | None = None
    rule: str
    severity: str = "error"
    message: str


class GateCheckResult(BaseModel):
    """Structured outcome for one gate stage."""

    gate_id: str
    name: str
    status: GateStatus
    duration_ms: int
    tool_used: str
    command: str | None = None
    summary: str
    diagnostics: list[DiagnosticItem] = Field(default_factory=list)


class PreCIGateReport(BaseModel):
    """Complete Pre-CI/CD Production AI verification report."""

    target_dir: str
    stack: str
    overall_status: str
    gates: list[GateCheckResult]
    failed_diagnostics_prompt: str
    timestamp: str


def _run_subprocess(
    cmd: Sequence[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 90,
) -> tuple[int, str, str]:
    """Execute a subprocess safely across Windows and POSIX with UTF-8 decoding."""
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd) if cwd else None,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        return 124, str(exc.stdout or ""), f"Command timed out after {timeout}s"
    except OSError as exc:
        return 127, "", str(exc)


_PROGRESS_LINE = re.compile(
    r"^\s*(Compiling|Checking|Downloaded|Downloading|Finished|Running|Fresh|Blocking|Locking|Adding|Updating"
    r"|Updated|Doc-tests|running \d+ tests?$|test \S+ \.\.\. ok$)"
)


def _signal_lines(text: str, max_lines: int = 40) -> str:
    """Toolchain output without progress noise, so the actual errors fit in the agent's feedback."""
    kept = [ln.rstrip() for ln in text.splitlines() if ln.strip() and not _PROGRESS_LINE.match(ln)]
    return "\n".join(kept[:max_lines])


def _find_local_or_global_binary(
    workspace_root: Path,
    name: str,
    win_rel_candidates: Sequence[str],
    posix_rel_candidates: Sequence[str],
) -> str | None:
    """Resolve binary from local toolchain first, then system PATH."""
    rel_candidates = win_rel_candidates if os.name == "nt" else posix_rel_candidates
    for rel in rel_candidates:
        candidate = (workspace_root / rel).resolve()
        if candidate.exists():
            return str(candidate)
    return shutil.which(name)


def _resolve_ast_grep_binary() -> str | None:
    """Resolve ast-grep without mistaking Linux's system /usr/bin/sg (newgrp) for it."""
    ast_grep = shutil.which("ast-grep")
    if ast_grep:
        return ast_grep
    sg = shutil.which("sg")
    if not sg:
        return None
    rc, out, _ = _run_subprocess([sg, "--version"], timeout=5)
    return sg if rc == 0 and "ast-grep" in out.lower() else None


def _extract_json_payload(raw_text: str) -> object | None:
    """Extract JSON object or array from noisy CLI output, preferring the outermost container."""
    cleaned = ANSI_ESCAPE_RE.sub("", raw_text).strip()
    if not cleaned:
        return None

    candidates: list[tuple[int, str, str]] = []
    for opener, closer in (("{", "}"), ("[", "]")):
        idx = cleaned.find(opener)
        if idx != -1:
            candidates.append((idx, opener, closer))

    for start, _, closer in sorted(candidates, key=lambda item: item[0]):
        end = cleaned.rfind(closer)
        if end > start:
            snippet = cleaned[start : end + 1]
            try:
                return json.loads(snippet)
            except json.JSONDecodeError:
                continue
    return None


def _place_biome_config(biome_bin: str, config_path: Path, target_dir: Path) -> Path | None:
    """Copy the Biome config into ``target_dir`` so Biome treats the target as its project.

    Relative plugin paths are rewritten to absolute ones. Returns the file written, which the
    caller removes afterwards, or None when the target already has its own Biome config (then
    the caller keeps using ``--config-path``).
    """
    target = target_dir.resolve()
    if any((target / name).exists() for name in ("biome.json", "biome.jsonc")):
        return None
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    base = config_path.resolve().parent
    plugins = config.get("plugins")
    if isinstance(plugins, list):
        config["plugins"] = [
            (base / p).resolve().as_posix() if isinstance(p, str) and not Path(p).is_absolute() else p
            for p in plugins
        ]
    local = target / "biome.json"
    try:
        local.write_text(json.dumps(config, indent=2), encoding="utf-8")
    except OSError:
        return None
    # Biome always checks its own config file: write it in Biome's format so the copy
    # never shows up as a formatting error in the code under review.
    _run_subprocess([biome_bin, "format", "--write", "biome.json"], cwd=target, timeout=30)
    return local


def _is_ignored_path(rel_path: Path, is_repo_root: bool) -> bool:
    """Determine if a path should be excluded from scanning."""
    if any(part in IGNORED_DIR_NAMES for part in rel_path.parts):
        return True
    if is_repo_root:
        posix_rel = rel_path.as_posix()
        for prefix in ROOT_SELF_IGNORED_PREFIXES:
            if posix_rel == prefix or posix_rel.startswith(f"{prefix}/"):
                return True
    return False


def _collect_files(
    target_dir: Path,
    workspace_root: Path,
    staged_files: list[Path] | None = None,
) -> list[Path]:
    """Collect candidate source files while respecting standard ignore rules."""
    resolved_target = target_dir.resolve()
    is_repo_root = resolved_target == workspace_root.resolve()

    if staged_files is not None:
        collected: list[Path] = []
        for path in staged_files:
            resolved = path.resolve()
            if not resolved.is_file():
                continue
            try:
                rel = resolved.relative_to(resolved_target)
            except ValueError:
                continue
            if not _is_ignored_path(rel, is_repo_root):
                collected.append(resolved)
        return sorted(collected)

    collected = []
    for path in resolved_target.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(resolved_target)
        if _is_ignored_path(rel, is_repo_root):
            continue
        collected.append(path)
    return sorted(collected)


def _rel_display(path: Path, base: Path) -> str:
    """Format a path relative to base when possible."""
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path)


def scan_secrets_builtin(files: Sequence[Path], base_dir: Path) -> list[DiagnosticItem]:
    """Scan text files for accidentally hardcoded keys or private key headers."""
    diagnostics: list[DiagnosticItem] = []
    for file_path in files:
        suffix = file_path.suffix.lower()
        if suffix in BINARY_EXTENSIONS or suffix == ".md" or file_path.name.endswith(".example"):
            continue
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        rel_file = _rel_display(file_path, base_dir)
        for line_no, line in enumerate(text.splitlines(), start=1):
            for rule_id, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    diagnostics.append(
                        DiagnosticItem(
                            file=rel_file,
                            line=line_no,
                            rule=f"secret/{rule_id}",
                            severity="error",
                            message=f"Potential hardcoded secret matched pattern '{rule_id}'.",
                        )
                    )
    return diagnostics


def scan_unsolicited_markdown(files: Sequence[Path], base_dir: Path) -> list[DiagnosticItem]:
    """Block unsolicited Markdown files generated inside a migration output repository."""
    diagnostics: list[DiagnosticItem] = []
    for file_path in files:
        if file_path.suffix.lower() != ".md":
            continue
        rel_file = _rel_display(file_path, base_dir)
        diagnostics.append(
            DiagnosticItem(
                file=rel_file,
                line=1,
                rule="policy/unsolicited-markdown",
                severity="error",
                message=(
                    f"Unsolicited Markdown file '{rel_file}' is forbidden in the migrated output repo. "
                    "Remove it and keep only executable code, tests, and config."
                ),
            )
        )
    return diagnostics


def scan_unimplemented_stubs(files: Sequence[Path], base_dir: Path) -> list[DiagnosticItem]:
    """Block placeholder/unavailable stubs in non-test production source files."""
    diagnostics: list[DiagnosticItem] = []
    for file_path in files:
        if file_path.suffix.lower() not in _CODE_SUFFIXES:
            continue
        rel_file = _rel_display(file_path, base_dir)
        if _TEST_FILE_RE.search(rel_file):
            continue
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line_no, raw_line in enumerate(text.splitlines(), start=1):
            stripped = raw_line.strip()
            if not stripped or stripped.startswith(("//", "#", "/*", "*")):
                continue
            for rule_id, pattern in STUB_PATTERNS:
                if pattern.search(raw_line):
                    diagnostics.append(
                        DiagnosticItem(
                            file=rel_file,
                            line=line_no,
                            rule=f"policy/{rule_id}",
                            severity="error",
                            message=(
                                "Unimplemented/unavailable stub detected in production code: "
                                "implement the real spec behavior instead of throwing a placeholder error."
                            ),
                        )
                    )
                    break
    return diagnostics


def _validate_python_sql_files(
    py_files: Sequence[Path], base_dir: Path
) -> list[DiagnosticItem]:
    """Validate SQL literals inside Python files using SQLGlot."""
    diagnostics: list[DiagnosticItem] = []
    for py_file in py_files:
        try:
            content = py_file.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            diagnostics.append(
                DiagnosticItem(
                    file=_rel_display(py_file, base_dir),
                    rule="sqlglot/read-error",
                    message=str(exc),
                )
            )
            continue

        literals, fstring_lines = extract_sql_literals(content)
        for line, clean_sql in literals:
            err = sql_parse_error(clean_sql)
            if err:
                diagnostics.append(
                    DiagnosticItem(
                        file=_rel_display(py_file, base_dir),
                        line=line,
                        rule="sqlglot/invalid-sql",
                        message=f"SQLGlot error: {err} | Query: {clean_sql[:60]}",
                    )
                )
        for line in fstring_lines:
            diagnostics.append(
                DiagnosticItem(
                    file=_rel_display(py_file, base_dir),
                    line=line,
                    rule="sqlglot/fstring-sql",
                    message="SQL built with an f-string (injection risk): use ? / %s placeholders",
                )
            )
    return diagnostics


class PreCIGateRunner:
    """Executes the 4-stage Pre-CI/CD Production AI Quality Gate."""

    def __init__(self, workspace_root: Path | None = None):
        self.workspace_root = (
            workspace_root.resolve()
            if workspace_root
            else Path(__file__).resolve().parents[2]
        )
        self.biome_prod_config = self.workspace_root / "gates" / "biome.production.json"
        self.biome_root_config = self.workspace_root / "biome.json"
        self.sg_config = self.workspace_root / "sgconfig.yml"

    def _biome_binary(self) -> str | None:
        return _find_local_or_global_binary(
            self.workspace_root,
            "biome",
            ["node_modules/.bin/biome.cmd", "node_modules/.bin/biome.exe"],
            ["node_modules/.bin/biome"],
        )

    def _tsc_binary(self, target_dir: Path) -> str | None:
        local_tsc = _find_local_or_global_binary(
            target_dir,
            "tsc",
            ["node_modules/.bin/tsc.cmd"],
            ["node_modules/.bin/tsc"],
        )
        if local_tsc:
            return local_tsc
        return _find_local_or_global_binary(
            self.workspace_root,
            "tsc",
            ["node_modules/.bin/tsc.cmd"],
            ["node_modules/.bin/tsc"],
        )

    def gate_0_secrets_and_policy(
        self, target_dir: Path, files: Sequence[Path]
    ) -> GateCheckResult:
        """Gate 0: Run secret scan, SQLGlot check, and ast-grep policy rules."""
        started = time.perf_counter()
        diagnostics: list[DiagnosticItem] = []
        tools_used: list[str] = []
        commands_run: list[str] = []

        # 1. Secret scanning
        gitleaks_bin = shutil.which("gitleaks")
        is_repo_root = target_dir.resolve() == self.workspace_root.resolve()
        if gitleaks_bin and not is_repo_root:
            tools_used.append("gitleaks")
            cmd = [gitleaks_bin, "detect", "--no-git", "--source", str(target_dir)]
            commands_run.append(" ".join(cmd))
            rc, out, err = _run_subprocess(cmd, cwd=target_dir, timeout=60)
            if rc != 0:
                diagnostics.append(
                    DiagnosticItem(
                        file=target_dir.name,
                        rule="gitleaks/secret-detected",
                        message=(out or err or "gitleaks detected secret leaks").strip()[:300],
                    )
                )
        else:
            tools_used.append("builtin-secret-scanner")
            diagnostics.extend(scan_secrets_builtin(files, target_dir))

        # 1b. Durable output-repo guardrails (unsolicited Markdown + unimplemented stubs)
        if not is_repo_root:
            md_diags = scan_unsolicited_markdown(files, target_dir)
            stub_diags = scan_unimplemented_stubs(files, target_dir)
            if md_diags or stub_diags:
                tools_used.append("output-policy-guards")
            diagnostics.extend(md_diags)
            diagnostics.extend(stub_diags)

        # 2. SQLGlot validation for Python files
        py_files = [f for f in files if f.suffix.lower() == ".py"]
        sql_py_files = (
            [f for f in py_files if f.name == "pre_ci_gate.py"]
            if is_repo_root
            else py_files
        )
        if sql_py_files:
            tools_used.append("sqlglot")
            diagnostics.extend(_validate_python_sql_files(sql_py_files, target_dir))

        # 3. ast-grep policy rules
        sg_bin = _resolve_ast_grep_binary()
        sg_py_files = (
            [f for f in py_files if f.name in {"pre_ci_gate.py", "pipeline_runner.py"}]
            if is_repo_root
            else py_files
        )
        policy_tool_missing = bool(sg_py_files) and not (sg_bin and self.sg_config.exists())
        if policy_tool_missing:
            tools_used.append("ast-grep (MISSING)")
        elif sg_py_files:
            tools_used.append("ast-grep")
            target_args = [str(f) for f in sg_py_files]
            cmd = [sg_bin, "scan", "--config", str(self.sg_config), "--json=compact", *target_args]
            commands_run.append(f"{Path(sg_bin).name} scan --config sgconfig.yml")
            rc, out, err = _run_subprocess(cmd, cwd=self.workspace_root, timeout=60)
            parsed = _extract_json_payload(out)
            if isinstance(parsed, list):
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    line_val = (
                        item.get("range", {}).get("start", {}).get("line")
                    )
                    line_no = int(line_val) + 1 if isinstance(line_val, int) else None
                    diagnostics.append(
                        DiagnosticItem(
                            file=str(item.get("file", "")),
                            line=line_no,
                            rule=f"ast-grep/{item.get('ruleId', 'policy')}",
                            severity=str(item.get("severity", "error")),
                            message=str(item.get("message", "ast-grep policy violation")),
                        )
                    )
            elif rc not in (0, 1):
                diagnostics.append(
                    DiagnosticItem(
                        file="sgconfig.yml",
                        rule="ast-grep/execution-error",
                        message=(err or out or "ast-grep execution failed").strip()[:300],
                    )
                )

        duration_ms = int((time.perf_counter() - started) * 1000)
        if diagnostics:
            status = GateStatus.FAIL
            summary = f"Blocked {len(diagnostics)} security/policy issue(s)"
        elif policy_tool_missing:
            # Never report PASS when the eval/stub policy scan could not run.
            status = GateStatus.SKIPPED_TOOL_MISSING
            summary = "ast-grep (or sgconfig.yml) not found: Python policy rules were NOT checked"
        else:
            status = GateStatus.PASS
            summary = f"Passed across {len(files)} file(s) ({', '.join(tools_used)})"
        return GateCheckResult(
            gate_id="gate_0",
            name="Gate 0: Secrets & Policy",
            status=status,
            duration_ms=duration_ms,
            tool_used=", ".join(tools_used),
            command=" && ".join(commands_run) if commands_run else None,
            summary=summary,
            diagnostics=diagnostics,
        )

    def gate_1_biome_v2(
        self,
        target_dir: Path,
        files: Sequence[Path],
        auto_fix: bool = False,
    ) -> GateCheckResult:
        """Gate 1: Run Biome v2 formatting, type-aware lint, and GritQL plugins."""
        started = time.perf_counter()
        biome_files = [f for f in files if f.suffix.lower() in BIOME_EXTENSIONS]
        if not biome_files:
            return GateCheckResult(
                gate_id="gate_1",
                name="Gate 1: Biome v2",
                status=GateStatus.SKIPPED_NO_FILES,
                duration_ms=int((time.perf_counter() - started) * 1000),
                tool_used="biome-v2",
                summary="No JS/TS/JSON/CSS/GraphQL files detected",
            )

        biome_bin = self._biome_binary()
        if not biome_bin:
            return GateCheckResult(
                gate_id="gate_1",
                name="Gate 1: Biome v2",
                status=GateStatus.SKIPPED_TOOL_MISSING,
                duration_ms=int((time.perf_counter() - started) * 1000),
                tool_used="biome-v2",
                summary="Biome binary not found (install @biomejs/biome)",
            )

        is_repo_root = target_dir.resolve() == self.workspace_root.resolve()
        config_path = (
            self.biome_root_config
            if is_repo_root and self.biome_root_config.exists()
            else self.biome_prod_config
        )
        if not config_path.exists():
            return GateCheckResult(
                gate_id="gate_1",
                name="Gate 1: Biome v2",
                status=GateStatus.FAIL,
                duration_ms=int((time.perf_counter() - started) * 1000),
                tool_used="biome-v2",
                summary=f"Missing Biome config at {config_path}",
                diagnostics=[
                    DiagnosticItem(
                        file=str(config_path),
                        rule="biome/missing-config",
                        message="Biome configuration file does not exist.",
                    )
                ],
            )

        # Biome only runs type-aware rules (domain "types", e.g. noFloatingPromises) on files
        # inside the project that owns the config. With --config-path pointing at gates/, the
        # target directory is outside that project and those rules silently report nothing,
        # so place a copy of the production config in the target for the duration of the run.
        local_config = None if is_repo_root else _place_biome_config(biome_bin, config_path, target_dir)
        config_args = [] if local_config else ["--config-path", str(config_path.resolve())]
        try:
            if auto_fix:
                fix_cmd = [biome_bin, "check", "--colors=off", *config_args, "--write", "."]
                _run_subprocess(fix_cmd, cwd=target_dir.resolve(), timeout=60)

            ci_cmd = [
                biome_bin,
                "ci",
                "--colors=off",
                *config_args,
                "--reporter=json",
                "--max-diagnostics=none",
                ".",
            ]
            rc, out, err = _run_subprocess(ci_cmd, cwd=target_dir.resolve(), timeout=60)
        finally:
            if local_config:
                local_config.unlink(missing_ok=True)
        duration_ms = int((time.perf_counter() - started) * 1000)

        diagnostics: list[DiagnosticItem] = []
        payload = _extract_json_payload(out) or _extract_json_payload(err)
        files_checked = len(biome_files)

        if isinstance(payload, dict):
            summary_obj = payload.get("summary", {})
            if isinstance(summary_obj, dict):
                files_checked = int(
                    summary_obj.get("unchanged", 0) + summary_obj.get("changed", 0)
                ) or len(biome_files)

            for diag in payload.get("diagnostics", []):
                if not isinstance(diag, dict):
                    continue
                severity = str(diag.get("severity", "error")).lower()
                if severity not in ("error", "fatal"):
                    continue
                loc = diag.get("location", {})
                start = loc.get("start", {}) if isinstance(loc, dict) else {}
                line_num = start.get("line") if isinstance(start, dict) else None
                diagnostics.append(
                    DiagnosticItem(
                        file=str(loc.get("path", "") if isinstance(loc, dict) else ""),
                        line=int(line_num) if isinstance(line_num, int) and line_num > 0 else None,
                        rule=str(diag.get("category", "biome")),
                        severity=severity,
                        message=str(diag.get("message", "Biome check failed")),
                    )
                )

        if rc != 0 and not diagnostics:
            diagnostics.append(
                DiagnosticItem(
                    file="biome",
                    rule="biome/ci-failure",
                    message=(err or out or f"Biome exited with status {rc}").strip()[:400],
                )
            )

        status = GateStatus.PASS if rc == 0 and not diagnostics else GateStatus.FAIL
        summary = (
            f"PASS: Checked {files_checked} file(s) with Biome v2 + GritQL"
            if status == GateStatus.PASS
            else f"FAIL: {len(diagnostics)} Biome/GritQL error(s) across {files_checked} file(s)"
        )
        return GateCheckResult(
            gate_id="gate_1",
            name="Gate 1: Biome v2",
            status=status,
            duration_ms=duration_ms,
            tool_used="biome-v2",
            command=" ".join(ci_cmd),
            summary=summary,
            diagnostics=diagnostics,
        )

    def _run_python_checks(
        self, target_dir: Path, py_files: Sequence[Path]
    ) -> tuple[GateStatus, list[str], list[DiagnosticItem], list[str]]:
        """Execute Python AST syntax, Ruff lint, and real Pytest suite."""
        diagnostics: list[DiagnosticItem] = []
        tools: list[str] = ["python-ast"]
        notes: list[str] = []
        is_repo_root = target_dir.resolve() == self.workspace_root.resolve()

        # 1. AST Syntax check
        if is_repo_root:
            for py_file in py_files:
                try:
                    import ast

                    ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=str(py_file))
                except SyntaxError as exc:
                    diagnostics.append(
                        DiagnosticItem(
                            file=_rel_display(py_file, target_dir),
                            line=exc.lineno,
                            rule="python/syntax-error",
                            message=exc.msg or "SyntaxError",
                        )
                    )
        else:
            ast_res = validate_module_syntax(target_dir)
            for err_msg in ast_res.get("errors", []):
                diagnostics.append(
                    DiagnosticItem(
                        file=target_dir.name,
                        rule="python/syntax-error",
                        message=err_msg,
                    )
                )

        # 2. Ruff lint
        ruff_bin = shutil.which("ruff")
        if not ruff_bin:
            tools.append("ruff (MISSING)")
            notes.append("ruff not found on PATH: Python lint/security rules were NOT checked")
        else:
            tools.append("ruff")
            ruff_targets = (
                [str(self.workspace_root / "engine" / "hooks" / "pre_ci_gate.py")]
                if is_repo_root
                else [str(f) for f in py_files]
            )
            if is_repo_root and (self.workspace_root / "engine" / "tests" / "test_pre_ci_gate.py").exists():
                ruff_targets.append(str(self.workspace_root / "engine" / "tests" / "test_pre_ci_gate.py"))

            cmd = [
                ruff_bin,
                "check",
                "--isolated",
                "--no-respect-gitignore",
                "--select",
                "E,F,B,S",
                "--ignore",
                "E501,S101,S105,S603,S607",
                "--output-format=json",
                *ruff_targets,
            ]
            rc, out, err = _run_subprocess(cmd, cwd=target_dir, timeout=60)
            parsed = _extract_json_payload(out)
            if isinstance(parsed, list):
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    loc = item.get("location", {})
                    row = loc.get("row") if isinstance(loc, dict) else None
                    file_disp = _rel_display(Path(str(item.get("filename", ""))), target_dir)
                    diagnostics.append(
                        DiagnosticItem(
                            file=file_disp,
                            line=int(row) if isinstance(row, int) else None,
                            rule=f"ruff/{item.get('code', 'lint')}",
                            severity="error",
                            message=str(item.get("message", "Ruff violation")),
                        )
                    )
            elif rc not in (0, 1):
                diagnostics.append(
                    DiagnosticItem(
                        file="ruff",
                        rule="ruff/execution-error",
                        message=(err or out).strip()[:300],
                    )
                )

        # 3. Real Pytest execution with local writable basetemp
        test_files = [
            f
            for f in py_files
            if f.name.startswith("test_") or f.name.endswith("_test.py")
        ]
        if test_files:
            tools.append("pytest")
            temp_parent = self.workspace_root / ".pytest_tmp"
            try:
                temp_parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                temp_parent = Path(tempfile.gettempdir()) / "penta_pytest_tmp"
                temp_parent.mkdir(parents=True, exist_ok=True)
            run_temp = temp_parent / f"gate_{uuid.uuid4().hex[:8]}"
            try:
                # Inside a git hook, GIT_INDEX_FILE/GIT_DIR point at the outer repo; tests that make their own
                # repos/worktrees would then write the wrong index (index.lock errors under lefthook).
                env = {k: v for k, v in os.environ.items() if k not in _GIT_REPO_ENV}
                if is_repo_root:
                    pytest_cwd = self.workspace_root / "engine"
                    pytest_target = str(self.workspace_root / "engine" / "tests")
                    env["PYTHONPATH"] = f"{self.workspace_root}{os.pathsep}{pytest_cwd}"
                else:
                    pytest_cwd = target_dir.resolve()
                    pytest_target = str(target_dir.resolve())
                    env["PYTHONPATH"] = (
                        f"{target_dir.resolve()}{os.pathsep}"
                        f"{target_dir.resolve().parent}{os.pathsep}"
                        f"{self.workspace_root}"
                    )

                cmd = [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-v",
                    "--basetemp",
                    str(run_temp),
                    pytest_target,
                ]
                # The workbench's own suite runs whole pipelines (~6 min); generated modules keep the 120 s cap.
                rc, out, err = _run_subprocess(cmd, cwd=pytest_cwd, env=env, timeout=900 if is_repo_root else 120)
                if rc != 0:
                    all_lines = (out + "\n" + err).strip().splitlines()
                    # The tail alone lists only test names; the "E ..." lines carry the cause the agent must fix.
                    causes = list(dict.fromkeys(ln.strip() for ln in all_lines if ln.lstrip().startswith("E ")))[:12]
                    tail = "\n".join(causes + ["..."] + all_lines[-10:]) if causes else "\n".join(all_lines[-15:])
                    diagnostics.append(
                        DiagnosticItem(
                            file="pytest",
                            rule="pytest/test-failure",
                            message=tail or f"pytest exited with code {rc}",
                        )
                    )
                else:
                    summary_line = next(
                        (ln.strip() for ln in reversed(out.splitlines()) if "passed" in ln),
                        "pytest passed",
                    )
                    notes.append(summary_line)
            finally:
                shutil.rmtree(run_temp, ignore_errors=True)
                if temp_parent.exists() and not any(temp_parent.iterdir()):
                    shutil.rmtree(temp_parent, ignore_errors=True)

        if diagnostics:
            status = GateStatus.FAIL
        elif not ruff_bin:
            status = GateStatus.SKIPPED_TOOL_MISSING
        else:
            status = GateStatus.PASS
        return status, tools, diagnostics, notes

    def _run_rust_checks(
        self, cargo_manifests: Sequence[Path]
    ) -> tuple[GateStatus, list[str], list[DiagnosticItem], list[str]]:
        """Execute real `cargo check` and `cargo test` for Rust crates."""
        cargo_bin = shutil.which("cargo")
        if not cargo_bin:
            return (
                GateStatus.SKIPPED_TOOL_MISSING,
                ["cargo"],
                [],
                ["Rust toolchain (cargo) not found on PATH"],
            )

        diagnostics: list[DiagnosticItem] = []
        notes: list[str] = []
        for manifest in cargo_manifests:
            crate_dir = manifest.parent
            for subcmd in (["check", "--message-format=short"], ["test"]):
                rc, out, err = _run_subprocess([cargo_bin, *subcmd], cwd=crate_dir, timeout=180)
                if rc != 0:
                    # stderr has compile errors, stdout has the failing tests' panics: keep both, drop progress.
                    diagnostics.append(
                        DiagnosticItem(
                            file=str(manifest.name),
                            rule=f"cargo/{subcmd[0]}",
                            message=_signal_lines(err + "\n" + out) or f"cargo {subcmd[0]} failed",
                        )
                    )
                    break
            else:
                notes.append(f"cargo check & test passed ({crate_dir.name})")

        return (GateStatus.FAIL if diagnostics else GateStatus.PASS), ["cargo"], diagnostics, notes

    def _run_go_checks(
        self, go_mods: Sequence[Path]
    ) -> tuple[GateStatus, list[str], list[DiagnosticItem], list[str]]:
        """Execute real `go vet` and `go test` for Go modules."""
        go_bin = shutil.which("go")
        if not go_bin:
            return (
                GateStatus.SKIPPED_TOOL_MISSING,
                ["go"],
                [],
                ["Go toolchain (go) not found on PATH"],
            )

        diagnostics: list[DiagnosticItem] = []
        notes: list[str] = []
        for mod_file in go_mods:
            mod_dir = mod_file.parent
            for subcmd in (["vet", "./..."], ["test", "./..."]):
                rc, out, err = _run_subprocess([go_bin, *subcmd], cwd=mod_dir, timeout=120)
                if rc != 0:
                    diagnostics.append(
                        DiagnosticItem(
                            file=str(mod_file.name),
                            rule=f"go/{subcmd[0]}",
                            message=_signal_lines(err + "\n" + out) or f"go {subcmd[0]} failed",
                        )
                    )
                    break
            else:
                notes.append(f"go vet & test passed ({mod_dir.name})")

        return (GateStatus.FAIL if diagnostics else GateStatus.PASS), ["go"], diagnostics, notes

    def _run_php_checks(
        self, target_dir: Path, php_files: Sequence[Path]
    ) -> tuple[GateStatus, list[str], list[DiagnosticItem], list[str]]:
        """Execute real PHP syntax lint without ever faking PASS when php is absent."""
        php_bin = shutil.which("php")
        if not php_bin:
            return (
                GateStatus.SKIPPED_TOOL_MISSING,
                ["php"],
                [],
                ["PHP CLI binary not installed; cannot run real PHP/Laravel checks"],
            )

        diagnostics: list[DiagnosticItem] = []
        for php_file in php_files:
            rc, out, err = _run_subprocess([php_bin, "-l", str(php_file)], cwd=target_dir, timeout=30)
            if rc != 0:
                diagnostics.append(
                    DiagnosticItem(
                        file=_rel_display(php_file, target_dir),
                        rule="php/syntax-error",
                        message=(err or out).strip()[:300],
                    )
                )

        notes = [f"php -l passed on {len(php_files)} file(s)"] if not diagnostics else []
        return (GateStatus.FAIL if diagnostics else GateStatus.PASS), ["php"], diagnostics, notes

    def _run_typescript_checks(
        self, target_dir: Path, ts_files: Sequence[Path], ts_configs: Sequence[Path]
    ) -> tuple[GateStatus, list[str], list[DiagnosticItem], list[str]]:
        """Run `tsc --noEmit` (when tsconfig.json exists) and real `node --test` on TS unit tests."""
        test_files = [
            f
            for f in ts_files
            if f.name.endswith((".test.ts", ".spec.ts", ".test.mts", ".spec.mts"))
        ]
        if not ts_configs and not test_files:
            return (
                GateStatus.PASS,
                ["biome-v2-types"],
                [],
                ["No tsconfig.json; TS linting covered by Biome v2 in Gate 1"],
            )

        tools: list[str] = []
        diagnostics: list[DiagnosticItem] = []
        notes: list[str] = []
        missing_tool = False

        if ts_configs:
            tsc_bin = self._tsc_binary(target_dir)
            if not tsc_bin:
                tools.append("tsc (MISSING)")
                notes.append("tsconfig.json found but TypeScript compiler (tsc) is not installed")
                missing_tool = True
            else:
                tools.append("tsc")
                workbench_types = self.workspace_root / "node_modules" / "@types"
                for tsconfig in ts_configs:
                    has_local_types = any(
                        (p / "node_modules" / "@types").is_dir()
                        for p in (tsconfig.parent, *tsconfig.parent.parents)
                    )
                    ephemeral_cfg: Path | None = None
                    active_cfg = tsconfig
                    if not has_local_types and workbench_types.is_dir():
                        ephemeral_cfg = tsconfig.parent / f".tsconfig.penta_gate.{uuid.uuid4().hex[:8]}.json"
                        ephemeral_cfg.write_text(
                            json.dumps(
                                {
                                    "extends": f"./{tsconfig.name}",
                                    "compilerOptions": {"typeRoots": [str(workbench_types.resolve())]},
                                }
                            )
                            + "\n",
                            encoding="utf-8",
                        )
                        active_cfg = ephemeral_cfg
                    try:
                        rc, out, err = _run_subprocess(
                            [tsc_bin, "--noEmit", "-p", str(active_cfg)],
                            cwd=tsconfig.parent,
                            timeout=90,
                        )
                    finally:
                        if ephemeral_cfg is not None:
                            ephemeral_cfg.unlink(missing_ok=True)
                    if rc != 0:
                        diagnostics.append(
                            DiagnosticItem(
                                file=_rel_display(tsconfig, target_dir),
                                rule="tsc/type-error",
                                message="\n".join((out + "\n" + err).strip().splitlines()[:25]),
                            )
                        )
                    else:
                        notes.append(f"tsc --noEmit passed ({tsconfig.parent.name})")

        if test_files:
            node_bin = shutil.which("node")
            if not node_bin:
                tools.append("node-test (MISSING)")
                notes.append("TS test files found but Node.js (node) is not installed")
                missing_tool = True
            else:
                tools.append("node-test")
                cmd = [
                    node_bin,
                    "--experimental-strip-types",
                    "--no-warnings",
                    "--test",
                    *[str(f) for f in test_files],
                ]
                rc, out, err = _run_subprocess(cmd, cwd=target_dir.resolve(), timeout=120)
                if rc != 0:
                    diagnostics.append(
                        DiagnosticItem(
                            file="node-test",
                            rule="node-test/test-failure",
                            message=_signal_lines(out + "\n" + err, max_lines=30)
                            or f"node --test exited with code {rc}",
                        )
                    )
                else:
                    notes.append(f"node --test passed ({len(test_files)} file(s))")

        if diagnostics:
            status = GateStatus.FAIL
        elif missing_tool:
            status = GateStatus.SKIPPED_TOOL_MISSING
        else:
            status = GateStatus.PASS
        return status, tools, diagnostics, notes

    def gate_2_polyglot_toolchain(
        self, target_dir: Path, files: Sequence[Path], stack: str = "auto"
    ) -> GateCheckResult:
        """Gate 2: Execute real language linters, compilers, and unit test suites."""
        started = time.perf_counter()
        norm_stack = (stack or "auto").strip().lower()

        py_files = [f for f in files if f.suffix.lower() == ".py"]
        cargo_manifests = [f for f in files if f.name == "Cargo.toml"]
        go_mods = [f for f in files if f.name == "go.mod"]
        php_files = [f for f in files if f.suffix.lower() == ".php"]
        composer_files = [f for f in files if f.name == "composer.json"]
        ts_files = [f for f in files if f.suffix.lower() in {".ts", ".tsx", ".mts"}]
        ts_configs = [f for f in files if f.name == "tsconfig.json"]
        ts_test_files = [
            f for f in ts_files if f.name.endswith((".test.ts", ".spec.ts", ".test.mts", ".spec.mts"))
        ]

        checks: list[tuple[GateStatus, list[str], list[DiagnosticItem], list[str]]] = []

        if norm_stack in ("python", "fastapi", "refactor") or (norm_stack == "auto" and py_files):
            if py_files:
                checks.append(self._run_python_checks(target_dir, py_files))
            elif norm_stack != "auto":
                checks.append((GateStatus.SKIPPED_NO_FILES, ["python"], [], ["No Python files found"]))

        if norm_stack == "rust" or (norm_stack == "auto" and cargo_manifests):
            if cargo_manifests:
                checks.append(self._run_rust_checks(cargo_manifests))
            elif norm_stack == "rust":
                checks.append((GateStatus.SKIPPED_NO_FILES, ["cargo"], [], ["No Cargo.toml found"]))

        if norm_stack in ("go", "golang") or (norm_stack == "auto" and go_mods):
            if go_mods:
                checks.append(self._run_go_checks(go_mods))
            elif norm_stack in ("go", "golang"):
                checks.append((GateStatus.SKIPPED_NO_FILES, ["go"], [], ["No go.mod found"]))

        if norm_stack in ("laravel", "php") or (norm_stack == "auto" and (php_files or composer_files)):
            if php_files or composer_files:
                checks.append(self._run_php_checks(target_dir, php_files))
            elif norm_stack in ("laravel", "php"):
                checks.append((GateStatus.SKIPPED_NO_FILES, ["php"], [], ["No PHP files found"]))

        if norm_stack == "typescript" or (norm_stack == "auto" and (ts_configs or ts_test_files)):
            if ts_files or ts_configs:
                checks.append(self._run_typescript_checks(target_dir, ts_files, ts_configs))
            elif norm_stack == "typescript":
                checks.append((GateStatus.SKIPPED_NO_FILES, ["tsc"], [], ["No TypeScript files found"]))

        duration_ms = int((time.perf_counter() - started) * 1000)
        if not checks:
            return GateCheckResult(
                gate_id="gate_2",
                name="Gate 2: Polyglot Toolchain & Tests",
                status=GateStatus.SKIPPED_NO_FILES,
                duration_ms=duration_ms,
                tool_used="none",
                summary=f"No matching backend/test toolchain files detected for stack='{norm_stack}'",
            )

        all_tools: list[str] = []
        all_diags: list[DiagnosticItem] = []
        all_notes: list[str] = []
        statuses: list[GateStatus] = []
        for st, tls, diags, nts in checks:
            statuses.append(st)
            for t in tls:
                if t not in all_tools:
                    all_tools.append(t)
            all_diags.extend(diags)
            all_notes.extend(nts)

        # A missing toolchain must not be hidden by another stack's PASS.
        if GateStatus.FAIL in statuses:
            final_status = GateStatus.FAIL
        elif GateStatus.SKIPPED_TOOL_MISSING in statuses:
            final_status = GateStatus.SKIPPED_TOOL_MISSING
        elif GateStatus.PASS in statuses:
            final_status = GateStatus.PASS
        else:
            final_status = GateStatus.SKIPPED_NO_FILES

        summary = "; ".join(all_notes) if all_notes else f"{final_status.value}: {len(all_diags)} issue(s)"
        if final_status == GateStatus.FAIL and not all_notes:
            summary = f"FAIL: {len(all_diags)} toolchain/test failure(s)"
        elif final_status == GateStatus.FAIL and all_notes:
            summary = f"FAIL ({len(all_diags)} issue(s)) | " + "; ".join(all_notes)

        return GateCheckResult(
            gate_id="gate_2",
            name="Gate 2: Polyglot Toolchain & Tests",
            status=final_status,
            duration_ms=duration_ms,
            tool_used=", ".join(all_tools),
            summary=summary,
            diagnostics=all_diags,
        )

    def gate_3_rea_parity(self, rea_evidence_path: Path | None = None) -> GateCheckResult:
        """Gate 3: Verify REA runtime/bundle Evidence parity when provided."""
        started = time.perf_counter()
        rea_bin = shutil.which("rea")
        rea_note = f"REA CLI ready ({rea_bin})" if rea_bin else "REA CLI not on PATH"

        if rea_evidence_path is None:
            return GateCheckResult(
                gate_id="gate_3",
                name="Gate 3: Behavior Parity (REA)",
                status=GateStatus.SKIPPED_NO_FILES,
                duration_ms=int((time.perf_counter() - started) * 1000),
                tool_used="rea",
                summary=f"No REA evidence bundle supplied ({rea_note})",
            )

        if not rea_evidence_path.exists():
            return GateCheckResult(
                gate_id="gate_3",
                name="Gate 3: Behavior Parity (REA)",
                status=GateStatus.FAIL,
                duration_ms=int((time.perf_counter() - started) * 1000),
                tool_used="rea",
                summary=f"REA evidence file not found: {rea_evidence_path}",
                diagnostics=[
                    DiagnosticItem(
                        file=str(rea_evidence_path),
                        rule="rea/missing-evidence",
                        message="Supplied REA evidence bundle does not exist.",
                    )
                ],
            )

        try:
            data = json.loads(rea_evidence_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return GateCheckResult(
                gate_id="gate_3",
                name="Gate 3: Behavior Parity (REA)",
                status=GateStatus.FAIL,
                duration_ms=int((time.perf_counter() - started) * 1000),
                tool_used="rea",
                summary=f"Invalid REA evidence JSON: {exc}",
                diagnostics=[
                    DiagnosticItem(
                        file=str(rea_evidence_path),
                        rule="rea/invalid-json",
                        message=str(exc),
                    )
                ],
            )

        has_identity = isinstance(data, dict) and (
            "evidence_id" in data or "records" in data or "normalized_result" in data
        )
        if not has_identity:
            return GateCheckResult(
                gate_id="gate_3",
                name="Gate 3: Behavior Parity (REA)",
                status=GateStatus.FAIL,
                duration_ms=int((time.perf_counter() - started) * 1000),
                tool_used="rea",
                summary="REA evidence JSON missing canonical evidence_id/records fields",
                diagnostics=[
                    DiagnosticItem(
                        file=str(rea_evidence_path),
                        rule="rea/invalid-envelope",
                        message="Missing evidence_id, records, or normalized_result.",
                    )
                ],
            )

        return GateCheckResult(
            gate_id="gate_3",
            name="Gate 3: Behavior Parity (REA)",
            status=GateStatus.PASS,
            duration_ms=int((time.perf_counter() - started) * 1000),
            tool_used="rea",
            summary=f"REA evidence envelope verified ({rea_note})",
        )

    def _get_staged_files(self) -> list[Path]:
        """Retrieve currently staged git file paths (Added, Copied, Modified)."""
        rc, out, _ = _run_subprocess(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
            cwd=self.workspace_root,
            timeout=30,
        )
        if rc != 0:
            return []
        staged: list[Path] = []
        for line in out.splitlines():
            rel = line.strip()
            if rel:
                staged.append((self.workspace_root / rel).resolve())
        return staged

    @staticmethod
    def _build_diagnostics_prompt(
        gates: Sequence[GateCheckResult], max_lines: int = 40, strict_tools: bool = True
    ) -> str:
        """Build a compact error summary for autonomous AI self-healing retries."""
        lines: list[str] = []
        for gate in gates:
            if gate.status == GateStatus.FAIL:
                if not gate.diagnostics:
                    lines.append(f"[{gate.gate_id}] {gate.summary}")
                    continue
                for diag in gate.diagnostics:
                    loc = f"{diag.file}:{diag.line}" if diag.line else diag.file
                    # Keep the lines: a compiler's error is often the last line of a multi-line message, and
                    # flattening + cutting at 220 chars left the agent only "Compiling tokio..." (seen with Rust).
                    msg_lines = diag.message.strip().splitlines() or [""]
                    lines.append(f"[{gate.gate_id}] {loc} ({diag.rule}): {msg_lines[0][:300]}")
                    lines.extend(f"    {ln[:300]}" for ln in msg_lines[1:30])
                    if len(lines) >= max_lines:
                        lines.append("... (truncated additional diagnostics)")
                        return "\n".join(lines)
            elif strict_tools and gate.status == GateStatus.SKIPPED_TOOL_MISSING:
                lines.append(f"[{gate.gate_id}] (tool-missing): {gate.summary}")
                if len(lines) >= max_lines:
                    lines.append("... (truncated additional diagnostics)")
                    return "\n".join(lines)
        return "\n".join(lines)

    def run(
        self,
        target_dir: Path,
        stack: str = "auto",
        auto_fix: bool = False,
        strict_tools: bool = True,
        rea_evidence_path: Path | None = None,
        staged_only: bool = False,
    ) -> PreCIGateReport:
        """Run all 4 Pre-CI/CD gates and return a structured PreCIGateReport."""
        resolved_target = target_dir.resolve()
        if not resolved_target.exists():
            missing_gate = GateCheckResult(
                gate_id="gate_0",
                name="Gate 0: Secrets & Policy",
                status=GateStatus.FAIL,
                duration_ms=0,
                tool_used="filesystem",
                summary=f"Target directory not found: {resolved_target}",
                diagnostics=[
                    DiagnosticItem(
                        file=str(resolved_target),
                        rule="filesystem/not-found",
                        message="Target directory does not exist.",
                    )
                ],
            )
            return PreCIGateReport(
                target_dir=str(resolved_target),
                stack=stack,
                overall_status="FAIL",
                gates=[missing_gate],
                failed_diagnostics_prompt=f"[gate_0] Target directory not found: {resolved_target}",
                timestamp=datetime.now(UTC).isoformat(),
            )

        staged_paths = self._get_staged_files() if staged_only else None
        if staged_only and not staged_paths:
            no_staged = GateCheckResult(
                gate_id="gate_0",
                name="Gate 0: Secrets & Policy",
                status=GateStatus.SKIPPED_NO_FILES,
                duration_ms=0,
                tool_used="git",
                summary="No staged files to check",
            )
            return PreCIGateReport(
                target_dir=str(resolved_target),
                stack=stack,
                overall_status="PASS",
                gates=[no_staged],
                failed_diagnostics_prompt="",
                timestamp=datetime.now(UTC).isoformat(),
            )

        files = _collect_files(resolved_target, self.workspace_root, staged_files=staged_paths)
        gates = [
            self.gate_0_secrets_and_policy(resolved_target, files),
            self.gate_1_biome_v2(resolved_target, files, auto_fix=auto_fix),
            self.gate_2_polyglot_toolchain(resolved_target, files, stack=stack),
            self.gate_3_rea_parity(rea_evidence_path=rea_evidence_path),
        ]

        has_fail = any(g.status == GateStatus.FAIL for g in gates)
        has_missing = strict_tools and any(
            g.status == GateStatus.SKIPPED_TOOL_MISSING for g in gates
        )
        overall_status = "FAIL" if (has_fail or has_missing) else "PASS"

        return PreCIGateReport(
            target_dir=str(resolved_target),
            stack=stack,
            overall_status=overall_status,
            gates=gates,
            failed_diagnostics_prompt=self._build_diagnostics_prompt(gates, strict_tools=strict_tools),
            timestamp=datetime.now(UTC).isoformat(),
        )


def _render_report(report: PreCIGateReport) -> None:
    """Render a clean terminal summary table using Rich."""
    console = Console(width=120)
    table = Table(
        title=f"Pre-CI/CD Production AI Gate -> {report.overall_status}",
        show_lines=True,
    )
    table.add_column("Gate", style="cyan")
    table.add_column("Status", no_wrap=True)
    table.add_column("Tool(s)")
    table.add_column("Time", justify="right", no_wrap=True)
    table.add_column("Summary")

    status_styles = {
        GateStatus.PASS: "[bold green]PASS[/bold green]",
        GateStatus.FAIL: "[bold red]FAIL[/bold red]",
        GateStatus.SKIPPED_NO_FILES: "[dim]SKIPPED_NO_FILES[/dim]",
        GateStatus.SKIPPED_TOOL_MISSING: "[yellow]SKIPPED_TOOL_MISSING[/yellow]",
    }

    for gate in report.gates:
        table.add_row(
            gate.name,
            status_styles.get(gate.status, gate.status.value),
            gate.tool_used,
            f"{gate.duration_ms} ms",
            gate.summary,
        )

    console.print(table)
    if report.failed_diagnostics_prompt:
        console.print("\n[bold red]Blocked Diagnostics (Agent Feedback):[/bold red]")
        console.print(report.failed_diagnostics_prompt)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for Pre-CI/CD Gate checks."""
    parser = argparse.ArgumentParser(
        description="Run Pre-CI/CD Production AI Quality Gates (Biome v2 + Polyglot Toolchains)"
    )
    parser.add_argument(
        "target_dir",
        nargs="?",
        default=".",
        help="Target directory to inspect (default: current directory)",
    )
    parser.add_argument(
        "--stack",
        default="auto",
        choices=["auto", "python", "fastapi", "refactor", "typescript", "rust", "golang", "go", "laravel", "php"],
        help="Target stack to verify (default: auto-detect)",
    )
    parser.add_argument(
        "--auto-fix",
        action="store_true",
        help="Run Biome safe auto-fix before strict CI verification",
    )
    parser.add_argument(
        "--strict-tools",
        action="store_true",
        default=True,
        help="Treat SKIPPED_TOOL_MISSING as overall FAIL (default; kept for compatibility)",
    )
    parser.add_argument(
        "--allow-missing-tools",
        dest="strict_tools",
        action="store_false",
        help="Local debugging only: let a gate whose tool is missing count as non-blocking",
    )
    parser.add_argument(
        "--staged-only",
        action="store_true",
        help="Inspect only git staged files",
    )
    parser.add_argument(
        "--rea-evidence",
        type=Path,
        default=None,
        help="Optional path to REA Evidence JSON for Gate 3 parity check",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable PreCIGateReport JSON",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    runner = PreCIGateRunner()
    report = runner.run(
        target_dir=Path(args.target_dir),
        stack=args.stack,
        auto_fix=args.auto_fix,
        strict_tools=args.strict_tools,
        rea_evidence_path=args.rea_evidence,
        staged_only=args.staged_only,
    )

    if args.json:
        print(report.model_dump_json(indent=2))
    else:
        _render_report(report)

    return 0 if report.overall_status == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
