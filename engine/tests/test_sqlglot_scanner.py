import pytest
from pathlib import Path
from core.sqlglot_scanner import SQLGlotScanner

def test_sqlglot_parse_query():
    scanner = SQLGlotScanner()
    query = "SELECT u.id, u.name, o.total FROM users u JOIN orders o ON u.id = o.user_id WHERE o.status = 'PAID'"
    res = scanner.parse_query(query)

    assert "users" in res["read_tables"]
    assert "orders" in res["read_tables"]
    assert len(res["joins"]) == 1
    assert res["joins"][0]["table"] == "orders"
    assert "user_id" in res["joins"][0]["on"]
    assert res["normalized"].startswith("SELECT")

def test_sqlglot_parse_schema(tmp_path):
    schema_sql = '''
    CREATE TABLE customers (
        id INTEGER PRIMARY KEY,
        name VARCHAR(100) NOT NULL
    );
    CREATE TABLE invoices (
        id INTEGER PRIMARY KEY,
        customer_id INTEGER REFERENCES customers(id),
        amount DECIMAL(10, 2)
    );
    '''
    schema_file = tmp_path / "schema.sql"
    schema_file.write_text(schema_sql.strip())

    scanner = SQLGlotScanner()
    res = scanner.parse_schema_file(schema_file)

    assert "customers" in res["tables"]
    assert "invoices" in res["tables"]
    assert len(res["relationships"]) == 1
    assert res["relationships"][0]["from_table"] == "invoices"
    assert res["relationships"][0]["to_table"] == "customers"
