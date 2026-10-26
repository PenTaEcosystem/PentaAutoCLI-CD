---
name: ecc-code-reviewer
description: Enforces code quality, Clean Architecture compliance, and security checks on uncommitted changes.
---

# ECC Code Reviewer Skill

When reviewing generated code:
1. Check typing annotations and Pydantic v2 schemas.
2. Ensure repository methods are isolated from HTTP or presentation layers.
3. Validate that pytest test files run cleanly with zero errors.
