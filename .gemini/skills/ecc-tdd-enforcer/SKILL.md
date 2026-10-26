---
name: ecc-tdd-enforcer
description: Generates exhaustive pytest suites verifying domain models, repositories, and services against SPEC requirements.
---

# ECC TDD Enforcer Skill

## Testing Standards
1. Create `target_codebase/<module>/tests/test_<module>.py`.
2. Implement tests for:
   - Positive business flow (creation, lookup, mutation).
   - Negative business flow (not found, constraint violation, invalid input).
   - In-memory database initialization using schema DDL.
3. Tests must be executable with `pytest` without requiring external network services.
