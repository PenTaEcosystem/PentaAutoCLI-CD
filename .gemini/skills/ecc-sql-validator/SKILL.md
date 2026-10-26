---
name: ecc-sql-validator
description: Validates SQL queries using SQLGlot AST, checks table lineage, and ensures syntax safety.
---

# ECC SQL Validator Skill

Use this skill when auditing or generating SQL queries:
1. Parse all SQL statements with `sqlglot.parse_one(query)`.
2. Ensure placeholder formatting is uniform (`?` for SQLite).
3. Confirm tables referenced exist in the schema DDL.
