import asyncio
import json
import os
import shutil
import stat
import sys
import uuid
from pathlib import Path

from engine.spec_generator.rule_extractor import extract_rules
from engine.spec_generator.spec_store import (
    APPROVED,
    CHANGED_AFTER_APPROVAL,
    CUSTOM_MARKER,
    DRAFT,
    answer,
    approve,
    refresh_spec,
    review_state,
    save_spec,
    spec_json_path,
    spec_md_path,
    write_brief,
)

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
FACTS = {"files": ["orders/legacy.py"], "functions": ["total"], "tables": [], "table_columns": {},
         "dependencies": [], "dead_code_candidates": []}


def _store(mdir: Path, facts=FACTS):
    spec = refresh_spec(mdir, "orders", facts, "python")
    write_brief(mdir, "orders", spec)
    save_spec(spec_json_path(mdir, "orders"), spec)
    return spec


def test_refresh_keeps_engineer_fields_and_approval(tmp_path):
    spec = _store(tmp_path)
    assert spec["plan"] == {"stack": "python", "persistence": "none"}  # no tables -> no invented DB
    spec["rules"] = [{"id": "R1", "text": "qty >= 0", "source": "orders/legacy.py:2"}]
    spec["plan"]["notes"] = "keep Decimal"
    spec_md_path(tmp_path, "orders").unlink()  # JSON edited: regenerate the brief from it
    write_brief(tmp_path, "orders", spec)
    save_spec(spec_json_path(tmp_path, "orders"), spec)
    assert review_state(tmp_path, "orders") == DRAFT

    approve(tmp_path, "orders", "tester")
    assert review_state(tmp_path, "orders") == APPROVED
    again = _store(tmp_path)  # Stage 3 re-run with unchanged facts
    assert again["rules"][0]["id"] == "R1" and again["plan"]["notes"] == "keep Decimal"
    assert review_state(tmp_path, "orders") == APPROVED  # deterministic brief keeps the approval


def test_edit_after_approval_revokes_it_and_hand_edits_survive(tmp_path):
    _store(tmp_path)
    approve(tmp_path, "orders", "tester")
    md = spec_md_path(tmp_path, "orders")
    md.write_text(CUSTOM_MARKER + "\n" + md.read_text(encoding="utf-8") + "- R9: engineer rule\n", encoding="utf-8")
    assert review_state(tmp_path, "orders") == CHANGED_AFTER_APPROVAL

    _store(tmp_path)  # Stage 3: the JSON wins, the hand edit is backed up, never silently lost
    assert "R9: engineer rule" not in md.read_text(encoding="utf-8")
    backups = list(tmp_path.glob("spec_orders.md.hand-edited-*.bak"))
    assert len(backups) == 1 and "R9: engineer rule" in backups[0].read_text(encoding="utf-8")
    assert review_state(tmp_path, "orders") == APPROVED  # the approved JSON render is back


FAKE_EXTRACTOR = '''
import json, sys
sys.stdin.read()
rules = [
    {"id": "R1", "text": "qty must be >= 0", "source": "orders/legacy.py:2", "examples": [{"input": {"qty": -1}, "expected": "ValueError"}]},
    {"id": "R2", "text": "invented rule", "source": "orders/legacy.py:99"},
]
print(json.dumps({"type": "result", "result": "done", "structured_output": {"rules": rules, "questions": ["Round before tax?"]}}))
'''


def test_rule_citations_are_verified_against_real_lines(tmp_path):
    repo = tmp_path / "repo"
    (repo / "orders").mkdir(parents=True)
    (repo / "orders" / "legacy.py").write_text("def total(qty, price):\n    if qty < 0: raise ValueError\n    return qty * price\n", encoding="utf-8")
    script = tmp_path / "fake_extractor.py"
    script.write_text(FAKE_EXTRACTOR, encoding="utf-8")
    extractors = [("claude", [str(tmp_path / "missing" / "claude.exe")], True), ("fake", [sys.executable, str(script)], True)]

    found = asyncio.run(extract_rules("orders", repo, ["orders/legacy.py"], extractors, cwd=tmp_path))

    assert found["extracted_by"] == "fake"  # missing claude -> next extractor
    by_id = {r["id"]: r for r in found["rules"]}
    assert by_id["R1"]["source_verified"] is True
    assert by_id["R2"]["source_verified"] is False  # cites a line that does not exist
    assert found["questions"] == ["Round before tax?"]


FAKE_CODER = '''
import pathlib
mod = pathlib.Path("orders"); (mod / "tests").mkdir(parents=True, exist_ok=True)
(mod / "service.py").write_text("def total(qty, price):\\n    if qty < 0:\\n        raise ValueError('qty')\\n    return qty * price\\n", encoding="utf-8")
(mod / "tests" / "test_service.py").write_text("from orders.service import total\\n\\n\\ndef test_total():\\n    assert total(2, 3) == 6\\n", encoding="utf-8")
print("wrote")
'''


def test_pipeline_stops_for_review_then_builds_only_the_approved_spec(tmp_path):
    from engine.pipeline_runner import AsyncPipelineRunner

    project = f"zz_review_{uuid.uuid4().hex[:6]}"
    src = tmp_path / "legacy"
    (src / "orders").mkdir(parents=True)
    (src / "orders" / "legacy.py").write_text("def total(qty, price):\n    if qty < 0: raise ValueError\n    return qty * price\n", encoding="utf-8")
    (tmp_path / "ex.py").write_text(FAKE_EXTRACTOR, encoding="utf-8")
    (tmp_path / "coder.py").write_text(FAKE_CODER, encoding="utf-8")

    runner = AsyncPipelineRunner(WORKSPACE_ROOT)
    runner.rule_extractors = [("fake", [sys.executable, str(tmp_path / "ex.py")], True)]
    runner.agents = [("fake", [sys.executable, str(tmp_path / "coder.py")])]
    mdir = WORKSPACE_ROOT / "specs" / project / "modules"

    def run():
        return asyncio.run(runner.run(repo_source=str(src), project_name=project, target_stack="python",
                                      use_cached_cli_if_available=True))

    try:
        first = run()
        assert first["status"] == "waiting_review"
        assert first["waiting_review"][0]["state"] == DRAFT
        assert not (WORKSPACE_ROOT / "specs" / project / "output" / f"{project}_clone" / "orders").exists()  # no code before sign-off
        spec = json.loads(spec_json_path(mdir, "orders").read_text(encoding="utf-8"))
        assert [r["source_verified"] for r in spec["rules"]] == [True, False]

        try:
            approve(mdir, "orders", "tester")
            raise AssertionError("approval must be refused while a question is open")
        except ValueError:
            pass
        answer(mdir, "orders", 1, "Round once, after tax")
        approve(mdir, "orders", "tester")
        assert "Round once, after tax" in spec_md_path(mdir, "orders").read_text(encoding="utf-8")
        second = run()
        assert second["status"] == "success", second
        assert (WORKSPACE_ROOT / "specs" / project / "output" / f"{project}_clone" / "orders" / "service.py").exists()

        path = spec_json_path(mdir, "orders")  # engineer edits the JSON after approval
        spec = json.loads(path.read_text(encoding="utf-8"))
        spec["rules"][0]["text"] = "qty must be > 0"
        path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        third = run()
        assert third["status"] == "waiting_review"
        assert third["waiting_review"][0]["state"] == CHANGED_AFTER_APPROVAL
    finally:
        for d in (WORKSPACE_ROOT / "specs" / project, WORKSPACE_ROOT / "repos" / project,
                  WORKSPACE_ROOT / "outputs" / f"{project}_clone", WORKSPACE_ROOT / "outputs" / ".worktrees" / f"{project}_clone"):
            # git marks object files read-only on Windows; clear the flag and retry
            if d.exists():
                shutil.rmtree(d, onerror=lambda fn, p, _: (os.chmod(p, stat.S_IWRITE), fn(p)))
            assert not d.exists()


def test_verify_source_formats(tmp_path):
    from engine.spec_generator.rule_extractor import verify_source

    (tmp_path / "juchu").mkdir()
    (tmp_path / "juchu" / "A.java").write_text("\n".join(f"line {i}" for i in range(1, 31)), encoding="utf-8")
    files = [r"juchu\A.java"]  # Windows-style path as stored by the scanner
    assert verify_source("juchu/A.java:8,23", tmp_path, files)
    assert verify_source("juchu/A.java:12-14", tmp_path, files)
    assert verify_source("juchu/A.java:1-2; juchu/A.java:10-12", tmp_path, files)
    assert verify_source("A.java:30", tmp_path, files)
    assert not verify_source("juchu/A.java:8,31", tmp_path, files)  # one spot past EOF
    assert not verify_source("juchu/B.java:1", tmp_path, files)  # not a module file
    assert not verify_source("somewhere in the code", tmp_path, files)


def test_corrupt_null_spec_is_quarantined_without_crashing(tmp_path):
    from engine.spec_generator.spec_store import load_spec

    bad = spec_json_path(tmp_path, "broken")
    bad.write_bytes(b"\x00" * 512)
    assert load_spec(bad) is None
    assert not bad.exists() and bad.with_name("broken.spec.json.corrupt").exists()


def test_rule_extractor_spills_oversized_non_stdin_prompt_and_resumes_checkpoints(tmp_path, monkeypatch):
    import engine.spec_generator.rule_extractor as extractor

    monkeypatch.setattr(extractor, "MAX_ARGV_PROMPT_CHARS", 120)
    monkeypatch.setattr(extractor, "MAX_SOURCE_CHARS", 120)
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    # Two files > 1 chunk total so checkpointing and spill-file delivery are both exercised.
    (repo / "m" / "A.java").write_text("class A { int tailA() { return 1; } }\n", encoding="utf-8")
    (repo / "m" / "B.java").write_text("class B { int tailB() { return 2; } }\n", encoding="utf-8")

    state_file = tmp_path / "calls.txt"
    script = tmp_path / "agy_like_extractor.py"
    script.write_text(
        "import json, pathlib, re, sys\n"
        "arg = sys.argv[sys.argv.index('-p') + 1]\n"
        "m = re.search(r\"from '([^']+)'\", arg)\n"
        "prompt = pathlib.Path(m.group(1)).read_text(encoding='utf-8') if m else arg\n"
        "files = sorted(set(re.findall(r'=== (\\S+) ===', prompt)))\n"
        "log = pathlib.Path(sys.argv[1])\n"
        "prev = log.read_text(encoding='utf-8').splitlines() if log.exists() else []\n"
        "log.write_text('\\n'.join([*prev, ','.join(files)]) + '\\n', encoding='utf-8')\n"
        "if files == ['m/B.java'] and prev.count('m/B.java') == 0:\n"
        "    print('backend transient error'); sys.exit(1)\n"
        "rules = [{'id': 'R1', 'text': 'rule ' + f, 'source': f + ':1'} for f in files]\n"
        "print(json.dumps({'status': 'SUCCESS', 'response': json.dumps({'interface': [], 'rules': rules, 'questions': []})}))\n",
        encoding="utf-8",
    )
    ckpt = tmp_path / "ckpt.json"
    # Run 1: fails on chunk 2/2, saving chunk 1 checkpoint on disk.
    monkeypatch.setattr(extractor, "MAX_EXTRACT_ATTEMPTS", 1)
    first = asyncio.run(extract_rules(
        "m", repo, ["m/A.java", "m/B.java"],
        [("agy_like", [sys.executable, str(script), str(state_file), "-p"], False)],
        cwd=tmp_path, checkpoint_path=ckpt,
    ))
    assert "error" in first and "chunk 2/2" in first["error"]
    assert ckpt.exists()
    assert not list(tmp_path.glob(".extract_prompt_*.txt"))  # temp prompt file always cleaned up

    # Run 2: resumes directly at chunk 2/2 without re-extracting m/A.java.
    second = asyncio.run(extract_rules(
        "m", repo, ["m/A.java", "m/B.java"],
        [("agy_like", [sys.executable, str(script), str(state_file), "-p"], False)],
        cwd=tmp_path, checkpoint_path=ckpt,
    ))
    assert "error" not in second
    assert second["rules"] and len(second["rules"]) == 2
    assert not ckpt.exists()
    assert state_file.read_text(encoding="utf-8").splitlines() == ["m/A.java", "m/B.java", "m/B.java"]


def test_find_legacy_test_files_and_uncovered_interfaces(tmp_path):
    from engine.spec_generator.rule_extractor import find_legacy_test_files
    from engine.spec_generator.spec_store import uncovered_interfaces

    repo = tmp_path / "repo"
    (repo / "app" / "javascript" / "shared" / "helpers" / "specs").mkdir(parents=True)
    (repo / "app" / "javascript" / "shared" / "helpers" / "colorHelper.js").write_text("export const x = 1;\n", encoding="utf-8")
    (repo / "app" / "javascript" / "shared" / "helpers" / "specs" / "colorHelper.spec.js").write_text("it('ok', () => {});\n", encoding="utf-8")
    (repo / "app" / "models").mkdir(parents=True)
    (repo / "spec" / "models").mkdir(parents=True)
    (repo / "app" / "models" / "account.rb").write_text("class Account; end\n", encoding="utf-8")
    (repo / "spec" / "models" / "account_spec.rb").write_text("RSpec.describe Account do end\n", encoding="utf-8")

    found = find_legacy_test_files(
        repo,
        [r"app\javascript\shared\helpers\colorHelper.js", "app/models/account.rb"],
    )
    assert found == [
        "app/javascript/shared/helpers/specs/colorHelper.spec.js",
        "spec/models/account_spec.rb",
    ]

    spec = {
        "interface": [
            {"name": "covered_fn", "params": ["x"]},
            {"name": "stub_risk_fn", "params": ["y"]},
        ],
        "rules": [
            {
                "id": "R1",
                "text": "rule",
                "examples": [{"entry": "covered_fn", "input": {"x": 1}, "expected": {"value": 2}}],
            }
        ],
    }
    assert uncovered_interfaces(spec) == ["stub_risk_fn"]
