import shutil
from pathlib import Path

import pytest

from engine.hooks.acceptance import entry_contract, run_suite, write_suite

CASES = [
    {"id": "R1#1", "entry": "calc_total", "input": {"qty": 2, "price": 3}, "expected": {"value": 6}},
    {"id": "R1#2", "entry": "calc_total", "input": {"qty": 4, "price": 25}, "expected": {"value": 100}},
    {"id": "R2#1", "entry": "calc_total", "input": {"qty": -1, "price": 3}, "expected": {"error": "数量エラー"}},
]

GO_SERVICE = """package orders

import "errors"

func CalcTotal(qty int64, price int64) (int64, error) {
	if qty < 0 {
		return 0, errors.New("数量エラー: 0以上")
	}
	return qty * price%s, nil
}
"""
GO_ENTRY = """package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"

	"orders"
)

type request struct {
	ID    string           `json:"id"`
	Entry string           `json:"entry"`
	Input map[string]int64 `json:"input"`
}

func main() {
	sc := bufio.NewScanner(os.Stdin)
	for sc.Scan() {
		var req request
		if err := json.Unmarshal(sc.Bytes(), &req); err != nil {
			continue
		}
		out := map[string]any{"id": req.ID}
		v, err := orders.CalcTotal(req.Input["qty"], req.Input["price"])
		if err != nil {
			out["error"] = err.Error()
		} else {
			out["value"] = v
		}
		b, _ := json.Marshal(out)
		fmt.Println(string(b))
	}
}
"""

TS_SERVICE = """export function calcTotal(qty: number, price: number): number {
  if (qty < 0) throw new Error("数量エラー: 0以上");
  return qty * price%s;
}
"""
TS_ENTRY = """import { createInterface } from "node:readline";
import { calcTotal } from "./service.ts";

const rl = createInterface({ input: process.stdin });
rl.on("line", (line: string) => {
  const req = JSON.parse(line);
  try {
    console.log(JSON.stringify({ id: req.id, value: calcTotal(req.input.qty, req.input.price) }));
  } catch (e) {
    console.log(JSON.stringify({ id: req.id, error: String((e as Error).message) }));
  }
});
"""


def _go_module(root: Path, bug: str = "") -> None:
    mod = root / "orders"
    (mod / "cmd" / "acceptance").mkdir(parents=True)
    (mod / "go.mod").write_text("module orders\n\ngo 1.21\n", encoding="utf-8")
    (mod / "orders.go").write_text(GO_SERVICE % bug, encoding="utf-8")
    (mod / "cmd" / "acceptance" / "main.go").write_text(GO_ENTRY, encoding="utf-8")


def _ts_module(root: Path, bug: str = "") -> None:
    mod = root / "orders"
    mod.mkdir(parents=True)
    (mod / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (mod / "service.ts").write_text(TS_SERVICE % bug, encoding="utf-8")
    (mod / "acceptance.ts").write_text(TS_ENTRY, encoding="utf-8")


@pytest.mark.parametrize("stack, make", [("golang", _go_module), ("typescript", _ts_module)])
def test_same_spec_cases_judge_other_languages(tmp_path, stack, make):
    tool = {"golang": "go", "typescript": "node"}[stack]
    if not shutil.which(tool):
        pytest.skip(f"{tool} not installed")
    suite = write_suite(tmp_path / "suite", "orders", CASES)

    make(tmp_path / "good")
    ok, _, summary, per_case = run_suite(suite, tmp_path / "good", stack, "orders")
    assert ok, summary
    assert per_case == {"R1#1": "passed", "R1#2": "passed", "R2#1": "passed"}

    make(tmp_path / "bad", " + 1")  # off-by-one the agent's own tests could agree with
    ok, feedback, summary, per_case = run_suite(suite, tmp_path / "bad", stack, "orders")
    assert not ok and summary == "1 passed, 2 failed"
    assert per_case["R2#1"] == "passed" and per_case["R1#1"] == "failed"
    assert "R1#1: calc_total(" in feedback and "expected value 6" in feedback


def test_missing_entry_explains_the_contract(tmp_path):
    if not shutil.which("go"):
        pytest.skip("go not installed")
    suite = write_suite(tmp_path / "suite", "orders", CASES)
    (tmp_path / "code" / "orders").mkdir(parents=True)
    ok, feedback, _summary, per_case = run_suite(suite, tmp_path / "code", "golang", "orders")
    assert not ok and set(per_case.values()) == {"failed"}
    assert "missing orders/cmd/acceptance/main.go" in feedback and "JSON lines" in feedback


def test_missing_toolchain_fails_instead_of_passing(tmp_path, monkeypatch):
    import engine.hooks.acceptance as acc
    suite = write_suite(tmp_path / "suite", "orders", CASES)
    monkeypatch.setattr(acc.shutil, "which", lambda name: None)
    ok, feedback, summary, _ = run_suite(suite, tmp_path, "laravel", "orders")
    assert not ok and "toolchain missing" in summary and "php" in feedback


def test_contract_text_is_stack_specific():
    assert "from juchu import" in entry_contract("python", "juchu")
    assert "src/bin/acceptance.rs" in entry_contract("rust", "juchu") and "JSON lines" in entry_contract("rust", "juchu")
    assert "juchu/cmd/acceptance/main.go" in entry_contract("golang", "juchu")
