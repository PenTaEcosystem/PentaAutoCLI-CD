"""
Spec acceptance tests: the approved spec's examples, run against the generated code by the pipeline.

The coding agent writes its own unit tests, so it can also write wrong code with matching wrong tests.
These cases come from the spec an engineer approved, live outside the agent's worktree (it cannot edit
them), and call the public interface the spec declares.

Python modules are imported directly (`from <module> import <entry>`). Every other stack exposes one small
language-neutral entry instead (see ENTRY_CONTRACT): JSON lines on stdin, JSON lines on stdout. That way the
same cases.json judges Rust, Go, TypeScript and PHP without a test runner per language.
"""

import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

PYTHON_STACKS = {"python", "fastapi", "refactor"}
PROCESS_STACKS = {"rust", "golang", "typescript", "laravel"}
ACCEPTANCE_STACKS = PYTHON_STACKS | PROCESS_STACKS
ACCEPTANCE_TIMEOUT_S = 120
BUILD_TIMEOUT_S = 600
EXE = ".exe" if os.name == "nt" else ""

ENTRY_PATHS = {
    "rust": "{m}/Cargo.toml with a binary target named `acceptance` (src/bin/acceptance.rs)",
    "golang": "{m}/cmd/acceptance/main.go (package main, inside the {m} Go module)",
    "typescript": "{m}/acceptance.ts (run with `node --experimental-strip-types`: plain TS, no enums/namespaces, write output via process.stdout.write, NOT console.log; use Node built-ins and only packages already installed in the workbench)",
    "laravel": "acceptance/{m}.php (requires vendor/autoload.php, run with `php`)",
}


def entry_contract(stack: str, module: str) -> str:
    """What the coding agent must build so the spec's acceptance cases can call the module."""
    if stack in PYTHON_STACKS:
        return (f"`from {module} import <name>` for each interface function; return the plain value, raise an "
                "exception whose message contains the error text. Non-integer numbers arrive as `decimal.Decimal`.")
    path = ENTRY_PATHS.get(stack, "").format(m=module)
    return (
        f"Acceptance entry: {path}. It reads JSON lines from stdin, one request per line: "
        '{"id": "R1#1", "entry": "<interface name>", "input": {<params>}} and prints exactly one JSON line '
        'per request to stdout: {"id": same, "value": <plain result>} or {"id": same, "error": "<error message>"}. '
        "Call the real module code for each entry; catch errors per request (never stop on one bad request). "
        "Parse non-integer numbers with an exact decimal type (not float); a decimal result may be printed as a "
        "JSON number or a string. Print nothing else to stdout."
    )

# Data-driven runner: cases.json holds the spec examples, so nothing from the spec is pasted into code.
RUNNER = '''import importlib
import json
import pathlib
from decimal import Decimal

import pytest

SUITE = json.loads(pathlib.Path(__file__).with_name("cases.json").read_text(encoding="utf-8"))


def _arg(v):
    return Decimal(str(v)) if isinstance(v, float) else v


def _same(actual, expected):
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return Decimal(str(actual)) == Decimal(str(expected))
        except Exception:
            return False
    return actual == expected


@pytest.mark.parametrize("case", SUITE["cases"], ids=[c["id"] for c in SUITE["cases"]])
def test_spec_example(case):
    fn = getattr(importlib.import_module(SUITE["module"]), case["entry"])
    kwargs = {k: _arg(v) for k, v in case["input"].items()}
    call = f"{case['entry']}(**{kwargs!r})"
    if "error" in case["expected"]:
        with pytest.raises(Exception) as err:
            fn(**kwargs)
        assert case["expected"]["error"] in str(err.value), (
            f"{case['id']}: {call} raised {err.value!r}, expected message containing {case['expected']['error']!r}"
        )
    else:
        actual = fn(**kwargs)
        assert _same(actual, case["expected"]["value"]), (
            f"{case['id']}: {call} returned {actual!r}, expected {case['expected']['value']!r}"
        )
'''


def write_suite(suite_dir: Path, module: str, cases: list[dict[str, Any]]) -> Path:
    shutil.rmtree(suite_dir, ignore_errors=True)
    suite_dir.mkdir(parents=True)
    (suite_dir / "cases.json").write_text(
        json.dumps({"module": module, "cases": cases}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (suite_dir / "test_spec_acceptance.py").write_text(RUNNER, encoding="utf-8")
    (suite_dir / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")  # don't inherit a parent project's config
    return suite_dir


def _case_results(junit_xml: Path, case_ids: list[str]) -> dict[str, str]:
    """Spec case id (R2#1) -> passed / failed, read from pytest's junit report."""
    results = {cid: "failed" for cid in case_ids}  # no report entry (collection error) counts as failed
    if not junit_xml.exists():
        return results
    for tc in ET.parse(junit_xml).getroot().iter("testcase"):
        name = tc.get("name", "")
        cid = name[name.find("[") + 1 : -1] if "[" in name else ""
        if cid in results:
            failed = any(child.tag in ("failure", "error") for child in tc)
            results[cid] = "failed" if failed else "passed"
    return results


def _same(actual: Any, expected: Any) -> bool:
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return Decimal(str(actual)) == Decimal(str(expected))
        except (InvalidOperation, ValueError, TypeError):
            return False
    return actual == expected


def _entry_command(stack: str, code_dir: Path, module: str, build_dir: Path) -> tuple[list[str] | None, str]:
    """(command that runs the acceptance entry, error). Compiled stacks are built once into build_dir."""
    tools = {"rust": "cargo", "golang": "go", "typescript": "node", "laravel": "php"}
    tool = shutil.which(tools[stack])
    if not tool:
        return None, f"toolchain missing: `{tools[stack]}` is not installed, the acceptance entry cannot run"
    mod_dir = code_dir / module
    if stack == "rust":
        manifest = mod_dir / "Cargo.toml"
        if not manifest.exists():
            return None, f"missing {module}/Cargo.toml (acceptance entry: binary target `acceptance`)"
        build = [tool, "build", "--quiet", "--manifest-path", str(manifest), "--bin", "acceptance",
                 "--target-dir", str(build_dir)]
        run, cwd = [str(build_dir / "debug" / f"acceptance{EXE}")], mod_dir
    elif stack == "golang":
        if not (mod_dir / "cmd" / "acceptance").is_dir():
            return None, f"missing {module}/cmd/acceptance/main.go"
        build = [tool, "build", "-o", str(build_dir / f"acceptance{EXE}"), "./cmd/acceptance"]
        run, cwd = [str(build_dir / f"acceptance{EXE}")], mod_dir
    elif stack == "typescript":
        entry = mod_dir / "acceptance.ts"
        if not entry.exists():
            return None, f"missing {module}/acceptance.ts"
        build, run, cwd = None, [tool, "--experimental-strip-types", "--no-warnings", str(entry)], mod_dir
    else:  # laravel / php
        entry = code_dir / "acceptance" / f"{module}.php"
        if not entry.exists():
            return None, f"missing acceptance/{module}.php"
        build, run, cwd = None, [tool, str(entry)], code_dir
    if build:
        proc = subprocess.run(build, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=BUILD_TIMEOUT_S, check=False)
        if proc.returncode != 0:
            tail = "\n".join((proc.stdout + "\n" + proc.stderr).strip().splitlines()[-25:])
            return None, f"acceptance entry does not build:\n{tail}"
    return run, ""


def _run_process_suite(suite_dir: Path, code_dir: Path, stack: str, module: str,
                       cases: list[dict[str, Any]]) -> tuple[bool, str, str, dict[str, str]]:
    all_failed = {c["id"]: "failed" for c in cases}
    header = "Spec acceptance tests FAILED (built from the approved spec examples; you cannot see or edit them).\n"
    build_dir = suite_dir / ".build"
    build_dir.mkdir(parents=True, exist_ok=True)
    try:
        cmd, error = _entry_command(stack, code_dir.resolve(), module, build_dir.resolve())
    except subprocess.TimeoutExpired:
        cmd, error = None, "acceptance entry build timed out"
    if cmd is None:
        return False, header + error + "\nContract: " + entry_contract(stack, module), error.splitlines()[0], all_failed
    requests = "".join(json.dumps({"id": c["id"], "entry": c["entry"], "input": c["input"]}, ensure_ascii=False) + "\n" for c in cases)
    try:
        proc = subprocess.run(cmd, input=requests, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=ACCEPTANCE_TIMEOUT_S, check=False,
                              cwd=str(code_dir / module if (code_dir / module).is_dir() else code_dir))
    except subprocess.TimeoutExpired:
        return False, header + "The acceptance entry timed out (it must exit at end of stdin).", "timeout", all_failed
    answers: dict[str, dict[str, Any]] = {}
    for line in proc.stdout.splitlines():
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(msg, dict) and "id" in msg:
            answers[str(msg["id"])] = msg
    per_case, problems = {}, []
    for c in cases:
        got, exp = answers.get(c["id"]), c["expected"]
        call = f"{c['entry']}({json.dumps(c['input'], ensure_ascii=False)})"
        if got is None:
            ok, why = False, "no response line for this id"
        elif "error" in exp:
            ok = "error" in got and exp["error"] in str(got["error"])
            why = f"returned {json.dumps(got, ensure_ascii=False)}, expected an error containing {exp['error']!r}"
        else:
            ok = "value" in got and _same(got["value"], exp["value"])
            why = f"returned {json.dumps(got, ensure_ascii=False)}, expected value {json.dumps(exp['value'], ensure_ascii=False)}"
        per_case[c["id"]] = "passed" if ok else "failed"
        if not ok:
            problems.append(f"{c['id']}: {call} {why}")
    passed = sum(v == "passed" for v in per_case.values())
    summary = f"{passed} passed, {len(cases) - passed} failed"
    if not problems:
        return True, "", summary, per_case
    stderr_tail = "\n".join(proc.stderr.strip().splitlines()[-10:])
    feedback = header + "\n".join(problems)[:5000] + (f"\nEntry stderr:\n{stderr_tail}" if stderr_tail else "")
    return False, feedback, summary, per_case


def run_suite(
    suite_dir: Path, code_dir: Path, stack: str = "python", module: str = ""
) -> tuple[bool, str, str, dict[str, str]]:
    """(passed, feedback for the agent, one-line summary, per-case results) for the module in code_dir."""
    suite = json.loads((suite_dir / "cases.json").read_text(encoding="utf-8"))
    cases = suite["cases"]
    if not cases:
        return True, "", "no executable spec examples", {}
    if stack in PROCESS_STACKS:
        return _run_process_suite(suite_dir, code_dir, stack, module or suite["module"], cases)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(code_dir.resolve())
    env["PYTHONIOENCODING"] = "utf-8"
    tmp = suite_dir / ".tmp"
    junit = suite_dir / "results.xml"
    junit.unlink(missing_ok=True)
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", "--color=no", "--basetemp", str(tmp),
           f"--junitxml={junit}", str(suite_dir)]
    try:
        proc = subprocess.run(cmd, cwd=str(suite_dir), env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=ACCEPTANCE_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return False, "Spec acceptance tests timed out.", "timeout", {c["id"]: "failed" for c in cases}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    per_case = _case_results(junit, [c["id"] for c in cases])
    lines = (proc.stdout + "\n" + proc.stderr).strip().splitlines()
    summary = next((ln.strip() for ln in reversed(lines) if " passed" in ln or " failed" in ln or " error" in ln), f"rc={proc.returncode}")
    if proc.returncode == 0:
        return True, "", summary, per_case
    detail = [ln.strip() for ln in lines if ln.lstrip().startswith(("E ", "FAILED", "ERROR"))]
    feedback = (
        "Spec acceptance tests FAILED (built from the approved spec examples; you cannot see or edit them). "
        "Make the public interface behave exactly as below:\n" + "\n".join(dict.fromkeys(detail))[:5000]
    )
    return False, feedback, summary, per_case
