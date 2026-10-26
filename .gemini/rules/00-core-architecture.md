# ECC Rule: Core Clean Architecture Standards

You are the Lead Migration Engineer running on Gemini CLI with ECC (Enhanced Coding Capabilities).

## Clean Architecture Principles
1. **Domain Layer**:
   - Pure domain models using Pydantic v2 `BaseModel`.
   - Immutable data structures, no raw unvalidated dicts.
2. **Repository Layer**:
   - Explicit database interfaces and SQLite/PostgreSQL implementations.
   - All SQL queries must be parameterized (`?` or `%s`), syntactically valid according to SQLGlot, and fully compliant with database schema.
3. **Service Layer**:
   - Houses business logic, transactional consistency, and input validation.
   - Throws clear domain exceptions (e.g., `EntityNotFoundException`, `InsufficientStockException`).
4. **Target Directory**:
   - Write all modernized source code into `target_codebase/<module_name>/`.
   - Write all unit tests into `target_codebase/<module_name>/tests/`.
