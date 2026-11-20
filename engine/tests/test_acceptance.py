import asyncio
import sys
from pathlib import Path

from engine.hooks.acceptance import run_suite, write_suite
from engine.pipeline.module_builder import build_module
from engine.spec_generator.spec_store import acceptance_cases, example_problem

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
INTERFACE = [{"name": "calc_total", "legacy": "Order.calcTotal", "params": ["qty", "price"]}]
SPEC = {
    "module": "orders",
    "interface": INTERFACE,
    "rules": [
        {"id": "R1", "text": "qty 1..999", "examples": [
            {"entry": "calc_total", "input": {"qty": 0, "price": 100}, "expected": {"error": "数量エラー"}},
            {"entry": "calc_total", "input": {"qty": 1, "price": 100}, "expected": {"value": 110}},
        ]},
        {"id": "R2", "text": ">= 100000 gets 5% off before 10% tax", "examples": [
            {"entry": "calc_total", "input": {"qty": 100, "price": 1000}, "expected": {"value": 104500}},
            {"entry": "calc_total", "input": {"qty": 3, "price": 33.33}, "expected": {"value": 109}},
            {"entry": "nope", "input": {}, "expected": {"value": 1}},  # not executable
            {"entry": "calc_total", "input": {"qty": 1}, "expected": "free text"},  # not executable
        ]},
    ],
}

CORRECT = '''from decimal import Decimal, ROUND_DOWN


def calc_total(qty, price):
    if not 1 <= qty <= 999:
        raise ValueError("数量エラー: 1～999")
    amount = Decimal(str(price)) * qty
    if amount >= 100000:
        amount *= Decimal("0.95")
    return (amount * Decimal("1.10")).quantize(Decimal(1), rounding=ROUND_DOWN)
'''
# Plausible AI mistake: the 5% discount is applied after tax and on the taxed total.
WRONG = CORRECT.replace(
    '    if amount >= 100000:\n        amount *= Decimal("0.95")\n    return (amount * Decimal("1.10"))',
    '    taxed = amount * Decimal("1.10")\n    if taxed >= 100000:\n        taxed *= Decimal("0.90")\n    return (taxed)',
)


def test_only_machine_checkable_examples_become_cases():
    assert WRONG != CORRECT
    assert [c["id"] for c in acceptance_cases(SPEC)] == ["R1#1", "R1#2", "R2#1", "R2#2"]
    assert "not in the interface" in example_problem({"entry": "nope", "input": {}, "expected": {"value": 1}}, INTERFACE)


def test_suite_passes_correct_code_and_explains_wrong_code(tmp_path):
    suite = write_suite(tmp_path / "suite", "orders", acceptance_cases(SPEC))
    for name, body in (("good", CORRECT), ("bad", WRONG)):
        (tmp_path / name / "orders").mkdir(parents=True)
        (tmp_path / name / "orders" / "__init__.py").write_text(body, encoding="utf-8")

    ok, _, summary, per_case = run_suite(suite, tmp_path / "good")
    assert ok and "4 passed" in summary and set(per_case.values()) == {"passed"}

    ok, feedback, _, per_case = run_suite(suite, tmp_path / "bad")
    assert not ok
    assert per_case["R2#1"] == "failed" and per_case["R1#1"] == "passed"  # the board knows which rule broke
    assert "R2#1" in feedback and "expected 104500" in feedback  # tells the agent exactly what to fix


# Agent that writes the WRONG rule plus a unit test agreeing with it (gate passes), and only fixes the
# code once the pipeline reports the spec acceptance failure.
FAKE_AGENT = '''
import pathlib, sys
prompt = sys.argv[sys.argv.index("-p") + 1]
mod = pathlib.Path("orders"); (mod / "tests").mkdir(parents=True, exist_ok=True)
body = CORRECT if "Spec acceptance tests FAILED" in prompt else WRONG
(mod / "__init__.py").write_text(body, encoding="utf-8")
(mod / "tests" / "test_orders.py").write_text(
    "from orders import calc_total\\n\\n\\ndef test_small_order():\\n    assert calc_total(1, 100) == 110\\n", encoding="utf-8")
print("wrote", "fix" if body == CORRECT else "first draft")
'''


def test_wrong_code_with_self_consistent_tests_is_caught_and_fixed(tmp_path):
    agent = tmp_path / "agent.py"
    agent.write_text(f"CORRECT = {CORRECT!r}\nWRONG = {WRONG!r}\n" + FAKE_AGENT, encoding="utf-8")
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    (ctx / "spec_orders.md").write_text("# spec", encoding="utf-8")
    (ctx / "slice_orders.xml").write_text("<slice/>", encoding="utf-8")
    lines = []

    async def sink(line):
        lines.append(line)

    res = asyncio.run(build_module(
        module="orders", output_repo=tmp_path / "out", worktrees_root=tmp_path / "wt",
        agents=[("fake", [sys.executable, str(agent)])],
        spec_path=ctx / "spec_orders.md", slice_path=ctx / "slice_orders.xml",
        stack="python", stack_label="Python", file_layout="orders/__init__.py",
        workspace_root=WORKSPACE_ROOT, on_line=sink, acceptance_cases=acceptance_cases(SPEC),
    ))

    assert res["status"] == "MERGED", res
    first, second = res["attempts"]
    assert first["gate"] == "PASS" and "failed" in first["acceptance"]  # gate alone would have merged it
    assert second["gate"] == "PASS" and "4 passed" in second["acceptance"]
    assert (tmp_path / "out" / "orders" / "__init__.py").read_text(encoding="utf-8") == CORRECT  # main got the fix
    suite = tmp_path / "wt" / ".acceptance-orders"
    assert suite.exists() and not suite.is_relative_to(tmp_path / "wt" / "wt-orders")  # outside the worktree
