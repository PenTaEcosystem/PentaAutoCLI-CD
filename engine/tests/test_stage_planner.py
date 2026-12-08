import json
from pathlib import Path

from engine.pipeline.stage_planner import format_stage_plan, plan_stages
from engine.pipeline_runner import _parse_target_modules, _repo_scan_fingerprint


def test_stage_planner_separates_runnable_scc_and_blocked_clean(tmp_path: Path):
    proj = tmp_path / "demo"
    (proj / "modules").mkdir(parents=True)
    (proj / "cli_sessions_ts").mkdir(parents=True)
    graph = {
        "modules": {
            "leaf_js": {"files": ["a.js"], "dependencies": []},
            "chain_js": {"files": ["b.js"], "dependencies": ["leaf_js"]},
            "scc_a": {"files": ["c.js"], "dependencies": ["scc_b"]},
            "scc_b": {"files": ["d.vue"], "dependencies": ["scc_a"]},
            "app_entry": {"files": ["main.js"], "dependencies": ["scc_a", "leaf_js"]},
        },
        "database": {"tables": {"users": {}, "orders": {}}},
    }
    (proj / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    (proj / "cli_sessions_ts" / "cli_leaf_js.json").write_text(
        json.dumps({"module": "leaf_js", "status": "MERGED"}), encoding="utf-8"
    )

    plan = plan_stages(proj, stack="typescript")
    t = plan["totals"]
    assert t["modules"] == 5
    assert t["stage1_runnable"] == 2
    assert t["stage1_done"] == 1
    assert t["stage1_remaining"] == 1
    assert t["stage2_cyclic"] == 2
    assert t["stage3_scc_blocked_clean"] == 1
    assert t["ddl_tables"] == 2
    assert [m["module"] for m in plan["stage_3"]["scc_blocked_clean"]] == ["app_entry"]
    assert len(plan["stage_2"]["recommended_cuts"]) >= 1
    assert plan["stage_2"]["recommended_cuts"][0]["unlocked_count"] == 2

    text = format_stage_plan(plan)
    assert "3-STAGE MODERNIZATION PLAN: demo" in text
    assert "app_entry" in text


def test_parse_target_modules_and_fingerprint(tmp_path: Path):
    assert _parse_target_modules(" a , B,a , ") == ["a", "b"]
    assert _parse_target_modules("") == []

    (tmp_path / "x.js").write_text("export const x = 1;\n", encoding="utf-8")
    fp1 = _repo_scan_fingerprint(tmp_path)
    assert fp1.startswith("fs:1:")
    (tmp_path / "y.js").write_text("export const y = 2;\n", encoding="utf-8")
    fp2 = _repo_scan_fingerprint(tmp_path)
    assert fp1 != fp2
