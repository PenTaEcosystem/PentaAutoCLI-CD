"""
Spec source B: an AI reads the legacy module (line-numbered) and proposes business rules, each citing
`file:line`. Every citation is then checked against the real files, so a rule the model invented, or one
pointing at the wrong place, is flagged for the engineer instead of silently entering the spec.
"""

import asyncio
import json
import re
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

try:
    from engine.core.source_text import read_source
except ImportError:
    from core.source_text import read_source

MAX_SOURCE_CHARS = 60000
MAX_LEGACY_TEST_CHARS = 20000
MAX_ARGV_PROMPT_CHARS = 20000  # Keep inline CLI prompts safely below the ~32K Windows command limit.
MAX_EXTRACT_ATTEMPTS = 2
EXTRACT_TIMEOUT_S = 600

RULES_SCHEMA = {
    "type": "object",
    "properties": {
        "interface": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "legacy": {"type": "string"},
                    "params": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "params"],
            },
        },
        "rules": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "text": {"type": "string"},
                    "source": {"type": "string"},
                    "examples": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "entry": {"type": "string"},
                                "input": {"type": "object"},
                                "expected": {
                                    "type": "object",
                                    "properties": {"value": {}, "error": {"type": "string"}},
                                },
                            },
                            "required": ["entry", "input", "expected"],
                        },
                    },
                },
                "required": ["id", "text", "source"],
            },
        },
        "questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["interface", "rules", "questions"],
}

# (name, argv, prompt_via_stdin). Stdin avoids the ~32K Windows command-line limit for big modules.
Extractor = tuple[str, Sequence[str], bool]


def find_legacy_test_files(repo_dir: Path, files: Sequence[str]) -> list[str]:
    """Locate matching legacy unit test files (e.g. specs/<stem>.spec.js, *_spec.rb, test_*.py)."""
    found: set[str] = set()
    for rel in files:
        p = Path(rel.replace("\\", "/"))
        parent = p.parent
        stem = p.stem
        suffix = p.suffix.lower()
        candidates: list[Path] = []
        if suffix in {".js", ".ts", ".jsx", ".tsx", ".vue", ".mjs", ".cjs", ".mts"}:
            for ext in (".spec.js", ".spec.ts", ".test.js", ".test.ts", ".spec.tsx", ".test.tsx"):
                candidates.extend([
                    parent / "specs" / f"{stem}{ext}",
                    parent / "__tests__" / f"{stem}{ext}",
                    parent / f"{stem}{ext}",
                    parent.parent / "specs" / f"{stem}{ext}",
                ])
        elif suffix == ".rb":
            sub = p.as_posix().removeprefix("app/")
            candidates.append(Path("spec") / Path(sub).with_name(f"{stem}_spec.rb"))
        elif suffix == ".py":
            candidates.extend([
                parent / "tests" / f"test_{stem}.py",
                parent / f"test_{stem}.py",
                Path("tests") / f"test_{stem}.py",
            ])
        elif suffix == ".go":
            candidates.append(parent / f"{stem}_test.go")
        elif suffix == ".php":
            candidates.extend([parent / f"{stem}Test.php", Path("tests") / f"{stem}Test.php"])
        for cand in candidates:
            full = repo_dir / cand
            if full.is_file():
                try:
                    found.add(full.resolve().relative_to(repo_dir.resolve()).as_posix())
                except ValueError:
                    found.add(cand.as_posix())
    return sorted(found)


def _format_legacy_tests(repo_dir: Path, test_files: Sequence[str]) -> str:
    """Pack discovered legacy test files up to MAX_LEGACY_TEST_CHARS as Golden Acceptance reference."""
    if not test_files:
        return ""
    parts: list[str] = []
    used = 0
    for rel in test_files:
        path = repo_dir / rel
        if not path.is_file():
            continue
        body = read_source(path)
        block = f"=== LEGACY TEST (reference only, do NOT cite in 'source'): {rel} ===\n{body}"
        if used + len(block) > MAX_LEGACY_TEST_CHARS:
            remaining = MAX_LEGACY_TEST_CHARS - used
            if remaining > 500:
                parts.append(block[:remaining] + "\n... [truncated]")
            break
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts)


def numbered_chunks(repo_dir: Path, files: Sequence[str]) -> list[str]:
    """Every line of every file, line-numbered, packed into chunks of at most MAX_SOURCE_CHARS.

    Nothing is dropped: a file longer than one chunk is cut into line ranges that keep their real numbers,
    so citations stay valid. (Truncating used to leave 97% of a big module unread without saying so.)
    """
    blocks: list[str] = []
    for rel in files:
        path = repo_dir / rel
        if not path.is_file():
            continue
        name = Path(rel).as_posix()
        lines = [f"{i:>5}| {ln}" for i, ln in enumerate(read_source(path).splitlines(), 1)]
        piece: list[str] = []
        piece_size = 0
        for ln in lines:
            if piece and piece_size + len(ln) + 1 > MAX_SOURCE_CHARS:
                blocks.append(f"=== {name} ===\n" + "\n".join(piece))
                piece, piece_size = [], 0
            piece.append(ln)
            piece_size += len(ln) + 1
        blocks.append(f"=== {name} ===\n" + "\n".join(piece))
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for block in blocks:
        if current and size + len(block) > MAX_SOURCE_CHARS:
            chunks.append("\n\n".join(current))
            current, size = [], 0
        current.append(block)
        size += len(block)
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def build_prompt(module: str, source: str) -> str:
    return (
        f"You extract the business rules of the legacy module '{module}' so engineers can review them "
        "before it is rewritten. Reply with JSON only, matching this shape:\n"
        '{"interface": [{"name": "snake_case_name", "legacy": "Class.method", "params": ["p1", "p2"]}], '
        '"rules": [{"id": "R1", "text": "...", "source": "path:line or path:start-end", '
        '"examples": [{"entry": "snake_case_name", "input": {"p1": 1, "p2": 2}, "expected": {"value": 3}}]}], '
        '"questions": ["..."]}\n'
        "- interface: one entry per public legacy operation the rewrite must keep, as a snake_case function "
        "name plus its parameter names (snake_case of the legacy ones). Acceptance tests will call exactly "
        "these functions.\n"
        "- One rule per validation, calculation, state change or error case. Keep original Japanese terms "
        "and error messages verbatim.\n"
        "- source: the exact file path and line numbers (from the numbered listing) where the rule lives.\n"
        "- examples: machine-checkable. entry = an interface name; input = keyword arguments using exactly "
        'its params (numbers as JSON numbers); expected = {"value": <plain return value>} or '
        '{"error": "<exact legacy error message text>"}. Aim to cover EVERY public function in interface '
        "with at least one real example; when legacy test files are provided, extract their concrete "
        "assertions and edge cases as Golden examples. Only give examples whose result is directly "
        "verified by the code or legacy tests; omit the rest.\n"
        "- questions: ambiguities a human must decide (rounding order, missing defaults, dead branches).\n"
        "- Never invent rules that are not in the code.\n\n"
        f"{source}"
    )


def _parse_payload(stdout: str) -> dict[str, Any] | None:
    """Accept Claude/agy --output-format json wrappers, a bare JSON reply, or JSON inside prose/fences."""
    candidates: list[Any] = []
    try:
        wrapper = json.loads(stdout)
        if isinstance(wrapper, dict):
            candidates += [
                wrapper.get("structured_output"),
                wrapper.get("result"),
                wrapper.get("response"),
                wrapper,
            ]
    except json.JSONDecodeError:
        candidates.append(stdout)
    for cand in candidates:
        if isinstance(cand, str):
            start, end = cand.find("{"), cand.rfind("}")
            if start == -1 or end <= start:
                continue
            try:
                cand = json.loads(cand[start : end + 1])
            except json.JSONDecodeError:
                continue
        if isinstance(cand, dict) and isinstance(cand.get("rules"), list):
            return cand
    return None


_SOURCE_RE = re.compile(r"^(?P<path>.+?):(?P<lines>\d+(?:-\d+)?(?:\s*,\s*\d+(?:-\d+)?)*)$")


def verify_source(source: str, repo_dir: Path, files: Sequence[str]) -> bool:
    """True only if every cited file belongs to the module and every cited line exists in it.

    Accepts `path:12`, `path:12-14`, `path:8,23` (several spots in one file), and `;`-separated multi-file spans.
    """
    segments = [seg.strip() for seg in (source or "").split(";") if seg.strip()]
    if not segments:
        return False
    for seg in segments:
        m = _SOURCE_RE.match(seg)
        if not m:
            return False
        cited = m.group("path").replace("\\", "/").lstrip("./")
        match = next(
            (f_posix for f in files if (f_posix := f.replace("\\", "/")).endswith(cited) or cited.endswith(f_posix)),
            None,
        )
        if match is None:
            return False
        n_lines = len(read_source(repo_dir / match).splitlines())
        for part in m.group("lines").split(","):
            start, _, end = part.strip().partition("-")
            if not 1 <= int(start) <= int(end or start) <= n_lines:
                return False
    return True


async def _run(argv: Sequence[str], prompt: str, via_stdin: bool, cwd: Path) -> tuple[int, str]:
    prompt_file: Path | None = None
    if via_stdin:
        args = list(argv)
    elif len(prompt) <= MAX_ARGV_PROMPT_CHARS:
        args = [*argv, prompt]
    else:
        # Spill oversized non-stdin prompts to a file inside cwd instead of silently truncating source code.
        cwd.mkdir(parents=True, exist_ok=True)
        prompt_file = cwd / f".extract_prompt_{uuid.uuid4().hex[:8]}.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        inline = (
            f"Read ALL instructions, dependency context, and legacy source code from '{prompt_file.name}' "
            "in the current working directory and reply ONLY with the exact JSON format requested inside it."
        )
        args = [*argv, inline]

    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=str(cwd),
            stdin=asyncio.subprocess.PIPE if via_stdin else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(
                proc.communicate(prompt.encode("utf-8") if via_stdin else None), EXTRACT_TIMEOUT_S
            )
        except TimeoutError:
            proc.kill()
            return -1, "timeout"
        return proc.returncode, out.decode("utf-8", errors="replace")
    finally:
        if prompt_file is not None:
            prompt_file.unlink(missing_ok=True)


def _load_checkpoint(checkpoint_path: Path | None, total_chunks: int) -> dict[str, dict[str, Any]]:
    if checkpoint_path is None or not checkpoint_path.exists():
        return {}
    try:
        data = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if data.get("total_chunks") != total_chunks or not isinstance(data.get("chunks"), dict):
        return {}
    return {k: v for k, v in data["chunks"].items() if isinstance(v, dict)}


def _save_checkpoint(checkpoint_path: Path | None, total_chunks: int, completed: dict[str, dict[str, Any]]) -> None:
    if checkpoint_path is None:
        return
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint_path.write_text(
        json.dumps({"total_chunks": total_chunks, "chunks": completed}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


async def extract_rules(
    module: str, repo_dir: Path, files: Sequence[str], extractors: Sequence[Extractor], cwd: Path,
    dependency_context: str = "", checkpoint_path: Path | None = None,
) -> dict[str, Any]:
    """Returns {"interface", "rules", "questions", "extracted_by", "chunks"} or {"error": ...}.

    Big modules are read in several chunks; results are merged and rule ids renumbered R1..Rn.
    When `checkpoint_path` is provided, completed chunks persist on disk so a transient failure
    on chunk K/N resumes from chunk K rather than discarding chunks 1..K-1.
    """
    chunks = numbered_chunks(repo_dir, files)
    if not chunks:
        return {"error": "no readable source files"}
    legacy_tests = find_legacy_test_files(repo_dir, files)
    legacy_test_block = _format_legacy_tests(repo_dir, legacy_tests)
    completed = _load_checkpoint(checkpoint_path, len(chunks))
    merged: dict[str, Any] = {
        "interface": [], "rules": [], "questions": [], "extracted_by": [],
        "chunks": len(chunks), "legacy_tests": legacy_tests,
    }
    for n, source in enumerate(chunks, 1):
        key = str(n)
        found = completed.get(key)
        if found is None:
            part = f"(part {n} of {len(chunks)} of this module: report only what this part shows)\n" if len(chunks) > 1 else ""
            if dependency_context:
                # Without this a caller's examples can't be computed ("calcZei is not in the provided source").
                part += (
                    "Modules this one calls (already specified elsewhere: use their behaviour to compute examples, "
                    "do not extract their rules here):\n" + dependency_context + "\n\n"
                )
            if legacy_test_block:
                part += (
                    "Matching legacy unit tests (ground truth for edge cases and Golden Acceptance examples; "
                    "do NOT cite these test paths in rule 'source' — cite only the module's source files):\n"
                    + legacy_test_block
                    + "\n\n"
                )
            found = await _extract_chunk(module, part + source, repo_dir, files, extractors, cwd)
            if "error" in found:
                return {"error": f"chunk {n}/{len(chunks)}: {found['error']}"}
            completed[key] = found
            _save_checkpoint(checkpoint_path, len(chunks), completed)
        known = {i["name"] for i in merged["interface"]}
        merged["interface"] += [i for i in found["interface"] if i["name"] not in known]
        for rule in found["rules"]:
            merged["rules"].append({**rule, "id": f"R{len(merged['rules']) + 1}"})
        merged["questions"] += [q for q in found["questions"] if q not in merged["questions"]]
        if found["extracted_by"] not in merged["extracted_by"]:
            merged["extracted_by"].append(found["extracted_by"])
    if checkpoint_path is not None:
        checkpoint_path.unlink(missing_ok=True)
    merged["extracted_by"] = ",".join(merged["extracted_by"])
    return merged


async def _extract_chunk(
    module: str, source: str, repo_dir: Path, files: Sequence[str], extractors: Sequence[Extractor], cwd: Path
) -> dict[str, Any]:
    prompt = build_prompt(module, source)
    errors = []
    for name, argv, via_stdin in extractors:
        payload = None
        last_detail = ""
        for attempt in range(1, MAX_EXTRACT_ATTEMPTS + 1):
            try:
                rc, out = await _run(argv, prompt, via_stdin, cwd)
            except FileNotFoundError:
                last_detail = "not installed"
                break
            payload = _parse_payload(out) if rc == 0 else None
            if payload is not None:
                break
            last_detail = f"rc={rc}, no rules JSON ({out.strip()[:200]})"
            if rc == -1 or attempt >= MAX_EXTRACT_ATTEMPTS:
                break
            await asyncio.sleep(1.5 * attempt)
        if payload is None:
            errors.append(f"{name}: {last_detail}")
            continue
        rules = []
        for i, r in enumerate(payload["rules"], 1):
            if not isinstance(r, dict) or not r.get("text"):
                continue
            rules.append({
                "id": str(r.get("id") or f"R{i}"),
                "text": str(r["text"]),
                "source": str(r.get("source", "")),
                "source_verified": verify_source(str(r.get("source", "")), repo_dir, files),
                "examples": [e for e in r.get("examples", []) if isinstance(e, dict)],
                "origin": f"ai:{name}",
            })
        questions = [str(q) for q in payload.get("questions", []) if str(q).strip()]
        interface = [
            {"name": str(i["name"]), "legacy": str(i.get("legacy", "")), "params": [str(p) for p in i.get("params", [])]}
            for i in payload.get("interface", [])
            if isinstance(i, dict) and str(i.get("name", "")).isidentifier()
        ]
        return {"interface": interface, "rules": rules, "questions": questions, "extracted_by": name}
    return {"error": "; ".join(errors) or "no extractor configured"}
