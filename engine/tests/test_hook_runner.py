import pytest
from pathlib import Path
from hooks.validate_syntax import validate_module_syntax
from hooks.validate_sql import validate_module_sql

def test_syntax_validator_pass(tmp_path):
    (tmp_path / "valid.py").write_text("def test(): return 123")
    res = validate_module_syntax(tmp_path)
    assert res["status"] == "PASS"
    assert len(res["errors"]) == 0

def test_syntax_validator_fail(tmp_path):
    (tmp_path / "invalid.py").write_text("def broken(: syntax_error")
    res = validate_module_syntax(tmp_path)
    assert res["status"] == "FAIL"
    assert len(res["errors"]) > 0

def test_sql_validator_pass(tmp_path):
    (tmp_path / "repo.py").write_text('''
sql = "SELECT id, name FROM users WHERE id = ?"
''')
    res = validate_module_sql(tmp_path)
    assert res["status"] == "PASS"

def test_sql_validator_fail(tmp_path):
    (tmp_path / "bad_repo.py").write_text('''
sql = "SELECT FROM WHERE GROUP BY ORDER BY"
''')
    res = validate_module_sql(tmp_path)
    assert res["status"] == "FAIL"
