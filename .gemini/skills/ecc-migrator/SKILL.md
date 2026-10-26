---
name: ecc-migrator
description: Migrates legacy procedural code into modern clean-architecture Python modules based on SPEC.md and Repomix slice XML.
---

# ECC Migrator Skill

## Workflow
1. Read the input `SPEC.md` and `slice_<module>.xml`.
2. Generate three core layers in `target_codebase/<module>/`:
   - `models.py`: Pydantic v2 schemas and data transfer objects.
   - `repository.py`: Parameterized SQL repository interacting with SQLite / DB.
   - `service.py`: Domain service implementing business workflows.
3. Completely purge any dead or deprecated code identified in `SPEC.md`.
4. Ensure all SQL queries pass `sqlglot` parsing.
