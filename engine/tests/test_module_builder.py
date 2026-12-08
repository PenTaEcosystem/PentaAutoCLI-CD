import asyncio
import subprocess
import sys
from pathlib import Path

from engine.pipeline.module_builder import MAX_FIX_ROUNDS, build_module

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]

# Fake coding agent: writes eval() code first; once the prompt carries gate feedback it writes a fix,
# unless FAKE_AGENT_MODE=bad, in which case it never learns.
FAKE_AGENT = '''
import os, pathlib, sys
prompt = sys.argv[sys.argv.index("-p") + 1]
fixing = "Verification FAILED" in prompt and os.environ.get("FAKE_AGENT_MODE") != "bad"
mod = pathlib.Path("orders")
(mod / "tests").mkdir(parents=True, exist_ok=True)
body = (
    "def total(qty, price):\\n    if qty < 0:\\n        raise ValueError('qty must be >= 0')\\n    return qty * price\\n"
    if fixing else
    "def total(qty, price):\\n    return eval('qty * price')\\n"
)
(mod / "service.py").write_text(body, encoding="utf-8")
(mod / "tests" / "test_service.py").write_text(
    "from orders.service import total\\n\\n\\ndef test_total():\\n    assert total(2, 3) == 6\\n", encoding="utf-8"
)
print("fixed" if fixing else "first draft")
'''


def _build(tmp_path: Path, broken_agents=()):
    agent = tmp_path / "fake_agent.py"
    agent.write_text(FAKE_AGENT, encoding="utf-8")
    ctx = tmp_path / "specs"
    ctx.mkdir()
    (ctx / "spec_orders.md").write_text("# Spec orders\nRULE: qty must be >= 0\n", encoding="utf-8")
    (ctx / "slice_orders.xml").write_text("<repomix_slice module='orders'/>", encoding="utf-8")
    lines = []

    async def sink(line: str) -> None:
        lines.append(line)

    res = asyncio.run(build_module(
        module="orders",
        output_repo=tmp_path / "out",
        worktrees_root=tmp_path / "wt",
        agents=[*broken_agents, ("fake", [sys.executable, str(agent)])],
        spec_path=ctx / "spec_orders.md",
        slice_path=ctx / "slice_orders.xml",
        stack="python",
        stack_label="Python Clean Architecture",
        file_layout="orders/service.py, orders/tests/test_service.py",
        workspace_root=WORKSPACE_ROOT,
        on_line=sink,
    ))
    return res, lines


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False).stdout


def test_gate_feedback_loop_fixes_and_merges(tmp_path, monkeypatch):
    monkeypatch.delenv("FAKE_AGENT_MODE", raising=False)
    res, lines = _build(tmp_path)

    assert res["status"] == "MERGED", res
    assert [a["gate"] for a in res["attempts"]] == ["FAIL", "PASS"]
    main_code = (tmp_path / "out" / "orders" / "service.py").read_text(encoding="utf-8")
    assert "eval" not in main_code and "ValueError" in main_code
    assert not (tmp_path / "wt" / "wt-orders").exists()
    assert "ai/orders" not in _git(tmp_path / "out", "branch")
    assert any("[gate] attempt 2" in ln for ln in lines)


def test_still_failing_module_never_reaches_main(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_AGENT_MODE", "bad")
    res, _ = _build(tmp_path)

    assert res["status"] == "NEEDS_HUMAN_REVIEW"
    assert len(res["attempts"]) == MAX_FIX_ROUNDS + 1
    assert not (tmp_path / "out" / "orders").exists()  # main untouched
    assert (tmp_path / "wt" / "wt-orders" / "orders" / "service.py").exists()  # kept for inspection
    assert "ai/orders" in _git(tmp_path / "out", "branch")
    assert "eval" in res["last_feedback"]


def test_falls_back_when_primary_agents_missing_or_dead(tmp_path, monkeypatch):
    monkeypatch.delenv("FAKE_AGENT_MODE", raising=False)
    broken = [
        ("claude", [str(tmp_path / "not_installed" / "claude.exe")]),  # not installed
        ("quota_out", [sys.executable, "-c", "import sys; sys.exit(1)"]),  # dies, writes nothing
    ]
    res, lines = _build(tmp_path, broken_agents=broken)

    assert res["status"] == "MERGED", res
    assert res["agent"] == "fake"
    assert {a["agent"] for a in res["attempts"]} == {"fake"}
    assert any("claude not found" in ln for ln in lines)
    assert any("quota_out exited 1" in ln for ln in lines)


def test_output_repo_never_tracks_build_caches(tmp_path):
    from engine.pipeline.module_builder import ensure_output_repo
    repo = tmp_path / "out"
    (repo / "mod" / "__pycache__").mkdir(parents=True)
    (repo / "mod" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "mod" / "__pycache__" / "a.cpython-313.pyc").write_bytes(b"old")
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "legacy run"], check=True)

    asyncio.run(ensure_output_repo(repo))  # an output repo made before the fix
    assert ".pyc" not in _git(repo, "ls-files")
    (repo / "mod" / "__pycache__" / "a.cpython-313.pyc").write_bytes(b"rewritten by running main")
    assert _git(repo, "status", "--porcelain") == ""  # main stays clean, so the next merge is not refused


def test_rerun_with_no_changes_verifies_existing_code_instead_of_failing(tmp_path, monkeypatch):
    monkeypatch.delenv("FAKE_AGENT_MODE", raising=False)
    first, _ = _build(tmp_path)
    assert first["status"] == "MERGED"
    noop = tmp_path / "noop_agent.py"
    noop.write_text("print('code already matches the spec, nothing to change')\n", encoding="utf-8")
    ctx = tmp_path / "specs"

    async def sink(line):
        pass

    again = asyncio.run(build_module(
        module="orders", output_repo=tmp_path / "out", worktrees_root=tmp_path / "wt",
        agents=[("noop", [sys.executable, str(noop)])],
        spec_path=ctx / "spec_orders.md", slice_path=ctx / "slice_orders.xml",
        stack="python", stack_label="Python Clean Architecture", file_layout="orders/service.py",
        workspace_root=WORKSPACE_ROOT, on_line=sink,
    ))
    assert again["status"] == "MERGED" and "No changes needed" in again["summary"]  # used to end in NEEDS_HUMAN_REVIEW
    assert len(again["attempts"]) == 1


STRAY_CONTEXT_AGENT = r'''
import pathlib, sys
add_dir = pathlib.Path(sys.argv[sys.argv.index("--add-dir") + 1])
prompt = sys.argv[sys.argv.index("-p") + 1]
if "No module files were created" in prompt:
    target = pathlib.Path("orders")
else:
    target = add_dir / "orders"
(target / "tests").mkdir(parents=True, exist_ok=True)
(target / "__init__.py").write_text(
    '"""Orders package."""\n\nfrom orders.service import double\n\n__all__ = ["double"]\n',
    encoding="utf-8",
)
(target / "service.py").write_text('"""Order service."""\n\n\ndef double(x: int) -> int:\n    return x * 2\n', encoding="utf-8")
(target / "tests" / "test_service.py").write_text(
    '"""Tests."""\n\nfrom orders import double\n\n\ndef test_double():\n    assert double(3) == 6\n',
    encoding="utf-8",
)
'''


def test_stray_write_into_readonly_context_is_flagged_even_with_acceptance(tmp_path):
    agent = tmp_path / "stray_agent.py"
    agent.write_text(STRAY_CONTEXT_AGENT, encoding="utf-8")
    ctx = tmp_path / "specs"
    ctx.mkdir()
    (ctx / "spec_orders.md").write_text("# Spec orders\n", encoding="utf-8")
    (ctx / "slice_orders.xml").write_text("<slice/>", encoding="utf-8")
    lines = []

    async def sink(line: str) -> None:
        lines.append(line)

    cases = [{"id": "R1#1", "entry": "double", "input": {"x": 4}, "expected": {"value": 8}}]
    res = asyncio.run(build_module(
        module="orders",
        output_repo=tmp_path / "out",
        worktrees_root=tmp_path / "wt",
        agents=[("fake", [sys.executable, str(agent)])],
        spec_path=ctx / "spec_orders.md",
        slice_path=ctx / "slice_orders.xml",
        stack="python",
        stack_label="Python Clean Architecture",
        file_layout="orders/__init__.py, orders/service.py, orders/tests/test_service.py",
        workspace_root=WORKSPACE_ROOT,
        on_line=sink,
        acceptance_cases=cases,
    ))
    assert res["status"] == "MERGED", res
    assert res["attempts"][0]["gate"] == "NO_FILES"
    assert res["attempts"][1]["gate"] == "PASS"
    assert res["acceptance_cases"] == {"R1#1": "passed"}
    assert not (tmp_path / "wt" / ".readonly-context-orders").exists()


def test_long_prompts_go_to_a_readonly_file_instead_of_the_command_line(tmp_path):
    import os

    from engine.pipeline.module_builder import (
        MAX_INLINE_PROMPT_BYTES,
        PROMPT_FILE,
        spill_prompt,
    )

    assert spill_prompt("short", tmp_path) == "short" and not (tmp_path / PROMPT_FILE).exists()
    # Measured in UTF-8 bytes: 7K chars of Vietnamese (3 bytes each) is over a Linux-safe argument.
    long_prompt = "Quy tắc nghiệp vụ " + "ệ" * (MAX_INLINE_PROMPT_BYTES // 3 + 1)
    inline = spill_prompt(long_prompt, tmp_path)
    assert str(tmp_path / PROMPT_FILE) in inline and len(inline.encode("utf-8")) < 1000
    assert (tmp_path / PROMPT_FILE).read_text(encoding="utf-8") == long_prompt
    assert not os.access(tmp_path / PROMPT_FILE, os.W_OK)  # the agent cannot rewrite its own instructions


def test_build_module_uses_slim_brief_json_and_escalates_retry_tier(tmp_path):
    import json

    from engine.spec_generator import spec_store

    primary_agent = tmp_path / "primary_agent.py"
    primary_agent.write_text(
        "import pathlib, sys\n"
        "prompt = sys.argv[sys.argv.index('-p') + 1]\n"
        "assert 'brief_orders.json' in prompt, prompt\n"
        "pkg = pathlib.Path('orders')\n"
        "(pkg / 'tests').mkdir(parents=True, exist_ok=True)\n"
        "(pkg / '__init__.py').write_text('\"\"\"Orders.\"\"\"\\n\\nfrom orders.service import double\\n\\n__all__ = [\"double\"]\\n', encoding='utf-8')\n"
        # Intentionally leave an unsolicited .md so Attempt 1 fails Gate 0 and triggers retry tier.
        "(pkg / 'NOTES.md').write_text('# stray\\n', encoding='utf-8')\n"
        "(pkg / 'service.py').write_text('\"\"\"Service.\"\"\"\\n\\n\\ndef double(x: int) -> int:\\n    return x * 2\\n', encoding='utf-8')\n"
        "(pkg / 'tests' / 'test_service.py').write_text('\"\"\"Tests.\"\"\"\\n\\nfrom orders import double\\n\\n\\ndef test_ok():\\n    assert double(2) == 4\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    retry_agent = tmp_path / "retry_agent.py"
    retry_agent.write_text(
        "import pathlib, sys\n"
        "prompt = sys.argv[sys.argv.index('-p') + 1]\n"
        "assert 'unsolicited-markdown' in prompt, prompt\n"
        "(pathlib.Path('orders') / 'NOTES.md').unlink(missing_ok=True)\n",
        encoding="utf-8",
    )

    ctx = tmp_path / "specs"
    ctx.mkdir()
    spec_data = {
        "module": "orders",
        "facts": {
            "files": [f"src/orders/file_{i}.py" for i in range(15)],
            "functions": [f"helper_fn_{i}" for i in range(25)],
            "tables": [],
            "table_columns": {},
            "dependencies": [],
        },
        "interface": [{"name": "double", "legacy": "double", "params": ["x"]}],
        "rules": [{"id": "R1", "text": "Returns x * 2.", "source": "orders.py:1", "examples": []}],
        "questions": [{"question": "Handle negative?", "answer": "Multiply by 2 as-is."}],
        "plan": {"stack": "python", "persistence": "none"},
    }
    spec_json = ctx / "orders.spec.json"
    spec_json.write_text(json.dumps(spec_data), encoding="utf-8")
    spec_store.write_brief(ctx, "orders", spec_data)
    (ctx / "slice_orders.xml").write_text("<slice/>", encoding="utf-8")

    lines = []

    async def sink(line: str) -> None:
        lines.append(line)

    res = asyncio.run(build_module(
        module="orders",
        output_repo=tmp_path / "out",
        worktrees_root=tmp_path / "wt",
        agents=[("primary", [sys.executable, str(primary_agent)])],
        retry_agents=[("retry", [sys.executable, str(retry_agent)])],
        spec_path=ctx / "spec_orders.md",
        spec_json_path=spec_json,
        slice_path=ctx / "slice_orders.xml",
        stack="python",
        stack_label="Python Clean Architecture",
        file_layout="orders/__init__.py, orders/service.py, orders/tests/test_service.py",
        workspace_root=WORKSPACE_ROOT,
        on_line=sink,
        acceptance_cases=[{"id": "R1#1", "entry": "double", "input": {"x": 5}, "expected": {"value": 10}}],
    ))

    assert res["status"] == "MERGED", res
    assert res["attempts"][0]["model_tier"] == "primary"
    assert res["attempts"][0]["gate"] == "FAIL"
    assert res["attempts"][1]["model_tier"] == "retry"
    assert res["attempts"][1]["agent"] == "retry"
    assert res["attempts"][1]["gate"] == "PASS"
    assert res["brief_stats"]["brief_file"] == "brief_orders.json"
    assert res["brief_stats"]["brief_bytes"] < res["brief_stats"]["legacy_md_bytes"]
    assert res["brief_stats"]["saved_pct"] > 0
