# ECC Rule: One-Shot Context Protocol (Google Pro Quota Preservation)

## Critical Quota Management
Google Pro accounts operate on strict rate limits and session quotas. Multi-agent swarms and high-turn conversational chatter exhaust quotas rapidly.

## Protocol Instructions
1. **No Sub-Agents**: DO NOT invoke, spawn, or delegate work to background sub-agents.
2. **One-Shot Execution**:
   - You receive the complete module context in a single prompt: `SPEC.md` + `slice_<module>.xml`.
   - Take advantage of Gemini's massive Context Window to read everything at once.
   - Output complete, fully implemented files. Never write placeholders like `// TODO`, `pass`, or `...`.
3. **Sequential Module Cadence**:
   - Focus exclusively on the single module assigned in the prompt.
   - When finished, emit all files directly to disk and prepare for local hook verification.
