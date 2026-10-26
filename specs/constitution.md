# Pentamarket Migration & Zero-Token SDD Constitution
<!-- Spec Kit (github/spec-kit) Constitution -->

## Core Principles

### I. Zero-Token Offline Pre-processing (Non-Negotiable)
- All initial parsing, AST scanning, and DDL schema extraction MUST be executed locally with Tree-sitter & SQLGlot.
- Token consumption before Spec generation MUST be strictly 0 tokens.

### II. Spec-Driven Development (SDD) Hierarchy
- Every feature or module migration MUST follow: **Constitution $\rightarrow$ Specification $\rightarrow$ Technical Plan $\rightarrow$ Tasks $\rightarrow$ Implementation**.
- AI agents are NEVER allowed to write raw implementation code without an approved, structured `SPEC.md`.

### III. One-Shot Context Execution with Google Pro (agy)
- Replace sprawling, unmanaged multi-agent swarms with deterministic One-Shot context packages (1 SPEC + 1 Slice XML + Constitution Rules).
- Execution is driven by `/Users/gooleseswsq1gmail.com/.local/bin/agy` under the Google Pro subscription (`gemini-3.8-flash-high` / `claude-sonnet-4-6`).

### IV. Autonomous Headless Execution (Zero Human-in-the-Loop Prompts)
- All tool and agent invocations MUST bypass interactive confirmation prompts via `--dangerously-skip-permissions` and `--mode accept-edits`.
- The user is NEVER interrupted or asked for permission during the automated migration loop.

### V. Local Verification Quality Gates (Strict Red-Green TDD)
- No code shall be committed to Git unless:
  1. AST Syntax validation passes 100%.
  2. SQLGlot parameterized query check passes (0 injection vectors).
  3. Pytest suite passes 10/10 tests in under 1 second.

**Version**: 1.0.0 | **Ratified**: 2026-10-22 | **Framework**: GitHub Spec Kit & Antigravity
