import json
import shutil
import uuid
from pathlib import Path

import pytest

from engine import mcp_server
from engine.spec_generator.board import build_board, running_path
from engine.spec_generator.spec_store import (
    approve,
    brief_sha256,
    refresh_spec,
    review_state,
    save_spec,
    spec_json_path,
    write_brief,
)

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
FACTS = {"files": ["x.java"], "functions": [], "tables": [], "table_columns": {}, "dependencies": [], "dead_code_candidates": []}


def _project(root: Path, deps: dict, specs: dict) -> Path:
    """specs: module -> list of (rule id, examples) ; deps: module -> [deps]."""
    (root / "modules").mkdir(parents=True)
    (root / "graph.json").write_text(json.dumps({"modules": {m: {"files": ["x.java"], "dependencies": deps.get(m, [])}
                                                             for m in set(deps) | set(specs) | {"legacy_extra"}}}), encoding="utf-8")
    for mod, rules in specs.items():
        spec = refresh_spec(root / "modules", mod, FACTS, "python")
        spec["interface"] = [{"name": "f", "params": ["x"]}]
        spec["rules"] = [{"id": rid, "text": rid, "source": "", "examples": ex} for rid, ex in rules]
        write_brief(root / "modules", mod, spec)
        save_spec(spec_json_path(root / "modules", mod), spec)
    return root


def _session(root: Path, mod: str, status: str, cases: dict) -> None:
    d = root / "cli_sessions"
    d.mkdir(exist_ok=True)
    (d / f"cli_{mod}.json").write_text(json.dumps({
        "module": mod, "status": status, "spec_sha256": brief_sha256(root / "modules", mod),
        "output_module_dir": f"outputs/x_clone/{mod}",
        "build": {"status": status, "summary": "", "acceptance_cases": cases, "attempts": [{}]},
    }), encoding="utf-8")


EX = {"entry": "f", "input": {"x": 1}, "expected": {"value": 1}}


def test_columns_and_tasks_follow_verification_not_hand_moves(tmp_path):
    root = _project(tmp_path / "p", {"app": ["tax"]}, {"tax": [("R1", [EX])], "app": [("R1", [EX, EX]), ("R2", [])], "draft_mod": [("R1", [EX])]})
    for m in ("tax", "app"):
        approve(root / "modules", m, "tester")
    cols = {c["module"]: c["column"] for c in build_board(root)["modules"]}
    assert cols == {"tax": "approved", "app": "blocked", "draft_mod": "draft", "legacy_extra": "backlog"}

    _session(root, "tax", "MERGED", {"R1#1": "passed"})
    board = {c["module"]: c for c in build_board(root)["modules"]}
    assert board["tax"]["column"] == "done" and board["app"]["column"] == "approved"  # unblocked by verified dep

    _session(root, "app", "NEEDS_HUMAN_REVIEW", {"R1#1": "passed", "R1#2": "failed"})
    app = {c["module"]: c for c in build_board(root)["modules"]}["app"]
    status = {t["id"]: t["status"] for t in app["tasks"]}
    assert app["column"] == "needs_review"
    assert status == {"IF:f": "done", "R1": "failed", "R2": "manual", "DEP:tax": "done"}

    running_path(root).write_text(json.dumps({"module": "app"}), encoding="utf-8")
    assert {c["module"]: c["column"] for c in build_board(root)["modules"]}["app"] == "running"


def test_build_from_an_older_spec_does_not_count_as_done(tmp_path):
    root = _project(tmp_path / "p", {}, {"tax": [("R1", [EX])]})
    approve(root / "modules", "tax", "tester")
    _session(root, "tax", "MERGED", {"R1#1": "passed"})
    spec = json.loads(spec_json_path(root / "modules", "tax").read_text(encoding="utf-8"))
    spec["rules"][0]["text"] = "changed"
    write_brief(root / "modules", "tax", spec)
    save_spec(spec_json_path(root / "modules", "tax"), spec)
    approve(root / "modules", "tax", "tester")  # re-approved, but the merged code is from the old spec
    assert build_board(root)["modules"][1]["column"] == "approved"


@pytest.fixture
def project_in_workspace():
    name = f"zz_b_{uuid.uuid4().hex[:6]}"
    root = WORKSPACE_ROOT / "specs" / name
    _project(root, {}, {"tax": [("R1", [EX])]})
    spec = json.loads(spec_json_path(root / "modules", "tax").read_text(encoding="utf-8"))
    spec["questions"] = [{"question": "Round down?", "answer": None}]
    write_brief(root / "modules", "tax", spec)
    save_spec(spec_json_path(root / "modules", "tax"), spec)
    yield name, root
    shutil.rmtree(root, ignore_errors=True)


def test_mcp_edits_go_to_json_and_there_is_no_approve_tool(project_in_workspace):
    name, root = project_in_workspace
    tool_names = {t.name for t in mcp_server.mcp._tool_manager.list_tools()}
    assert tool_names == {"list_modules", "get_spec", "answer_question", "upsert_rule", "set_plan_notes"}
    assert not any("approv" in t for t in tool_names)

    mcp_server.answer_question(name, "tax", 1, "Yes, down")
    approve(root / "modules", "tax", "tester")
    assert review_state(root / "modules", "tax") == "APPROVED"
    msg = mcp_server.upsert_rule(name, "tax", "negative amounts are rejected", examples=[{"entry": "nope", "input": {}, "expected": {"value": 1}}])
    assert "R2" in msg and "not executable" in msg
    assert review_state(root / "modules", "tax") == "CHANGED_AFTER_APPROVAL"  # chat edits need a new human sign-off
    assert "negative amounts are rejected" in (root / "modules" / "spec_tax.md").read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        mcp_server.get_spec("../etc", "tax")


def test_board_api_answer_approve_and_generated_brief_is_protected(project_in_workspace):
    from starlette.testclient import TestClient

    from web import server

    name, _root = project_in_workspace
    client = TestClient(server.app)
    assert name in client.get("/api/board/projects").json()["projects"]
    cards = {c["module"]: c for c in client.get("/api/board", params={"project": name}).json()["modules"]}
    assert cards["tax"]["open_questions"][0]["n"] == 1 and cards["legacy_extra"]["column"] == "backlog"
    assert client.get("/board").status_code == 200

    r = client.post("/api/specs/approve", json={"project": name, "module": "tax", "approved_by": "tester"})
    assert r.status_code == 409  # open question
    assert client.post("/api/specs/answer", json={"project": name, "module": "tax", "number": 1, "text": "down"}).status_code == 200
    assert client.post("/api/specs/approve", json={"project": name, "module": "tax", "approved_by": "tester"}).status_code == 200

    r = client.post("/api/specs", json={"rel_path": f"{name}/modules/spec_tax.md", "content": "# hacked"})
    assert r.status_code == 409 and "save the JSON" in r.json()["error"]
    r = client.post("/api/modules/revert", json={"project": name, "module": "tax"})
    assert r.status_code == 409  # nothing to revert: no failed build


def test_prefer_agents_reorders_and_filters():
    from engine.pipeline_runner import AsyncPipelineRunner
    runner = AsyncPipelineRunner(WORKSPACE_ROOT)
    runner.agents = [("claude", ["c"]), ("agy", ["a"])]
    runner.rule_extractors = [("claude", ["c"], True), ("agy", ["a"], False)]
    runner.prefer_agents(["agy", "claude"])
    assert [a[0] for a in runner.agents] == ["agy", "claude"] and runner.rule_extractors[0][0] == "agy"
    runner.prefer_agents(["agy"])
    assert [a[0] for a in runner.agents] == ["agy"]
    with pytest.raises(ValueError):
        runner.prefer_agents(["claude"])  # filtered out above: nothing left to run


def test_board_spec_editor_api(project_in_workspace):
    from starlette.testclient import TestClient

    from web import server

    name, _root = project_in_workspace
    client = TestClient(server.app)
    spec = client.get("/api/specs/json", params={"project": name, "module": "tax"}).json()
    assert spec["module"] == "tax"
    spec["interface"].append({"name": "g", "params": ["y"]})  # interface is editable from the board now
    r = client.post("/api/specs", json={"rel_path": f"{name}/modules/tax.spec.json", "content": json.dumps(spec)})
    assert r.status_code == 200 and "g(y)" in r.json()["content"]
    assert client.post("/api/pipeline/start", json={"agents": ["gemini"]}).status_code == 400


def test_main_page_is_the_board_and_split_preview_is_guarded():
    from starlette.testclient import TestClient

    from web import server
    client = TestClient(server.app)
    assert "Spec Kanban" in client.get("/").text and client.get("/legacy").status_code == 404  # old dashboard removed
    assert client.get("/api/split", params={"repo": "../engine"}).status_code == 400  # only folders inside repos/
    assert client.post("/api/pipeline/start", json={"max_modules": "lots"}).status_code == 400


def test_delete_project_needs_the_name_and_removes_specs_and_generated_code(project_in_workspace):
    from starlette.testclient import TestClient

    from web import server

    name, root = project_in_workspace
    out = root / "output" / f"{name}_rust"
    out.mkdir(parents=True)
    (out / "lib.rs").write_text("// generated", encoding="utf-8")
    client = TestClient(server.app)
    assert client.post("/api/projects/delete", json={"project": "../engine", "confirm": "../engine"}).status_code == 404
    assert client.post("/api/projects/delete", json={"project": name, "confirm": "wrong"}).status_code == 400
    assert root.exists()
    r = client.post("/api/projects/delete", json={"project": name, "confirm": name})
    assert r.status_code == 200 and r.json()["deleted"] == [f"specs/{name}"]
    assert not root.exists()


def test_board_flags_circular_dependencies_and_blocks_them(tmp_path):
    root = _project(tmp_path / "p", {"alpha": ["beta"], "beta": ["alpha"], "leaf": []}, {
        "alpha": [("R1", [EX])],
        "beta": [("R1", [EX])],
        "leaf": [("R1", [EX])],
    })
    for m in ("alpha", "beta", "leaf"):
        approve(root / "modules", m, "tester")
    board = build_board(root)
    assert board["dag_clean"] is False
    assert board["cycle_groups"] == [["alpha", "beta"]]
    cards = {c["module"]: c for c in board["modules"]}
    assert cards["leaf"]["dag_clean"] is True and cards["leaf"]["column"] == "approved"
    assert cards["alpha"]["dag_clean"] is False and cards["alpha"]["cycle_peers"] == ["beta"]
    assert cards["beta"]["dag_clean"] is False and cards["beta"]["cycle_peers"] == ["alpha"]
    assert cards["alpha"]["column"] == "blocked" and cards["beta"]["column"] == "blocked"

    # Once an engineer approves a contract cutting alpha -> beta, the board reflects the unblocked DAG.
    from engine.spec_generator.spec_store import add_contracts

    add_contracts(root, [("alpha", "beta")], "engineer")
    board_after = build_board(root)
    assert board_after["dag_clean"] is True
    cards_after = {c["module"]: c for c in board_after["modules"]}
    assert cards_after["alpha"]["column"] == "approved"
    assert cards_after["beta"]["column"] == "blocked"  # waiting for alpha to merge first
