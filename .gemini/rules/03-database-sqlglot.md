# ECC Rule: SQLGlot Compliance & Database Integrity

## SQL Safety & Cleanliness
1. All queries must be valid standard SQL parseable by `sqlglot`.
2. Do NOT use string concatenation (`f"SELECT ... WHERE id = '{id}'"`) or formatting for parameters.
3. Use query parameterization (`?` or `%s`) exclusively.
4. Verify that all table and column names referenced in queries exist in the provided schema DDL.
5. Queries must be formatted consistently and cleanly.
