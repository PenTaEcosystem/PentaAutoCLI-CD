"""
SQLGlot Scanner
Standardizes SQL queries, extracts data lineage (tables, joins, operations),
and parses database schema DDL with 0% token consumption.
"""

from pathlib import Path
from typing import Any, Dict, List, Set, Tuple
import sqlglot
from sqlglot import exp


def _strip_outer_quotes(text: str) -> str:
    text = text.strip()
    if len(text) >= 2:
        if (text.startswith('"""') and text.endswith('"""')) or (text.startswith("'''") and text.endswith("'''")):
            return text[3:-3].strip()
        if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
            return text[1:-1].strip()
    return text


class SQLGlotScanner:
    def __init__(self, dialect: str = "sqlite"):
        self.dialect = dialect

    def parse_query(self, raw_query: str) -> Dict[str, Any]:
        """Normalize a query and extract read/write tables, columns, and operations."""
        cleaned = _strip_outer_quotes(raw_query)
        # Replace placeholders for dialect parsing
        cleaned = cleaned.replace("?", "1").replace("%s", "'param'")
        
        try:
            parsed = sqlglot.parse_one(cleaned, read=self.dialect)
        except Exception:
            try:
                parsed = sqlglot.parse_one(cleaned)
            except Exception as e:
                return {
                    "raw": raw_query,
                    "normalized": raw_query,
                    "error": str(e),
                    "read_tables": [],
                    "write_tables": [],
                    "joins": [],
                }

        normalized = parsed.sql(pretty=True)
        read_tables: Set[str] = set()
        write_tables: Set[str] = set()
        joins: List[Dict[str, str]] = []

        # Find tables based on statement type
        if isinstance(parsed, exp.Select):
            for t in parsed.find_all(exp.Table):
                if t.name:
                    read_tables.add(t.name.lower())
        elif isinstance(parsed, exp.Insert):
            t = parsed.this
            if isinstance(t, exp.Schema):
                t = t.this
            if isinstance(t, exp.Table) and t.name:
                write_tables.add(t.name.lower())
            for st in parsed.find_all(exp.Select):
                for t in st.find_all(exp.Table):
                    if t.name:
                        read_tables.add(t.name.lower())
        elif isinstance(parsed, exp.Update):
            t = parsed.this
            if isinstance(t, exp.Table) and t.name:
                write_tables.add(t.name.lower())
        elif isinstance(parsed, exp.Delete):
            t = parsed.this
            if isinstance(t, exp.Table) and t.name:
                write_tables.add(t.name.lower())

        # Find JOIN relationships
        for join in parsed.find_all(exp.Join):
            join_table = join.this
            table_name = join_table.name if isinstance(join_table, exp.Table) else str(join_table)
            on_cond = join.args.get("on")
            joins.append({
                "table": table_name.lower() if table_name else "unknown",
                "on": on_cond.sql() if on_cond else "implicit",
            })

        return {
            "raw": raw_query,
            "normalized": normalized,
            "operation": parsed.key.upper() if hasattr(parsed, "key") else "QUERY",
            "read_tables": sorted(list(read_tables)),
            "write_tables": sorted(list(write_tables)),
            "joins": joins,
        }

    def parse_schema_file(self, schema_file: Path) -> Dict[str, Any]:
        """Parse DDL schema file and build table definitions with relationships."""
        if not schema_file.exists():
            return {}

        content = schema_file.read_text(encoding="utf-8")
        tables: Dict[str, Dict[str, Any]] = {}
        relationships: List[Dict[str, str]] = []

        try:
            statements = sqlglot.parse(content, read=self.dialect)
        except Exception:
            statements = sqlglot.parse(content)

        for stmt in statements:
            if isinstance(stmt, exp.Create) and isinstance(stmt.this, exp.Schema):
                table_exp = stmt.this.this
                table_name = table_exp.name.lower() if isinstance(table_exp, exp.Table) else str(table_exp).lower()
                columns = []
                foreign_keys = []

                # Columns and constraints
                schema = stmt.this
                for col_def in schema.expressions:
                    if isinstance(col_def, exp.ColumnDef):
                        col_name = col_def.name
                        col_type = col_def.kind.sql() if col_def.kind else "TEXT"
                        columns.append({"name": col_name, "type": col_type})

                        # Inline REFERENCES
                        ref = col_def.find(exp.Reference)
                        if ref:
                            tbl_node = ref.find(exp.Table)
                            ref_table = tbl_node.name.lower() if tbl_node else str(ref.this).lower()
                            foreign_keys.append({"from_col": col_name, "to_table": ref_table})
                            relationships.append({
                                "from_table": table_name,
                                "from_col": col_name,
                                "to_table": ref_table,
                            })

                tables[table_name] = {
                    "columns": columns,
                    "foreign_keys": foreign_keys,
                    "raw_sql": stmt.sql(pretty=True),
                }

        return {
            "tables": tables,
            "relationships": relationships,
        }
