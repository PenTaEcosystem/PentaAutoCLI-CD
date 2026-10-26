# ECC Rule: Test-Driven Development (TDD) Workflow

## Strict TDD Mandate
Every module migration MUST implement comprehensive unit tests:
1. **Red Stage**: Draft test cases defining expected business behavior before or alongside implementation.
2. **Green Stage**: Implement models, repository, and service methods until all tests pass.
3. **Refactor Stage**: Optimize structure, ensure zero dead code, and verify type safety.

## Testing Guidelines
- Use `pytest` for all unit tests.
- Use SQLite in-memory databases (`:memory:`) or mocks for repository tests.
- Cover normal execution flows, boundary conditions, and negative error cases.
- Every test file must execute cleanly with zero errors when run by local hooks (`pytest target_codebase/<module>/tests/`).
