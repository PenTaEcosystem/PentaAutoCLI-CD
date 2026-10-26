import pytest
from pathlib import Path
from core.tree_sitter_scanner import TreeSitterScanner

def test_tree_sitter_scan_python_file(tmp_path):
    py_code = '''
import os
import hashlib

def calculate_hash(data: str) -> str:
    # Query inside function
    sql = "SELECT id, name FROM users WHERE id = ?"
    return hashlib.sha256(data.encode()).hexdigest()

def unused_old_routine():
    return None
'''
    test_file = tmp_path / "sample.py"
    test_file.write_text(py_code.strip())

    scanner = TreeSitterScanner()
    res = scanner.scan_file(test_file)

    assert res["language"] == "python"
    assert len(res["functions"]) == 2

    fn_names = [f["name"] for f in res["functions"]]
    assert "calculate_hash" in fn_names
    assert "unused_old_routine" in fn_names

    dead_candidates = [f["name"] for f in res["functions"] if f["is_dead_candidate"]]
    assert "unused_old_routine" in dead_candidates

    calc_fn = next(f for f in res["functions"] if f["name"] == "calculate_hash")
    assert len(calc_fn["embedded_sqls"]) > 0
    assert "SELECT" in calc_fn["embedded_sqls"][0]
