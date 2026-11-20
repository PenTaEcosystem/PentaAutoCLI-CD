import asyncio
import json
import sys
from pathlib import Path

import engine.core.module_splitter as splitter
import engine.spec_generator.rule_extractor as extractor
from engine.core.graph_builder import GraphBuilder
from engine.core.module_splitter import build_order, split_modules
from engine.pipeline_runner import AsyncPipelineRunner
from engine.spec_generator.spec_store import save_spec, spec_json_path


def _java(path: Path, cls: str, body: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(f"package x;\n// 業務 {cls}\npublic class {cls} {{\n    public int run() {{ {body} return 1; }}\n}}\n".encode("cp932"))


def test_maven_tree_is_split_by_package_then_by_references(tmp_path, monkeypatch):
    monkeypatch.setattr(splitter, "MAX_MODULE_FILES", 4)
    base = tmp_path / "src/main/java/jp/co/acme"
    _java(base / "juchu/JuchuService.java", "JuchuService", "new ZaikoCheck();")  # juchu uses zaiko
    _java(base / "juchu/JuchuDao.java", "JuchuDao")
    _java(base / "zaiko/ZaikoCheck.java", "ZaikoCheck")
    # one flat package of 6 files = two groups of 3 that only reference each other
    for g in ("Alpha", "Bravo"):
        for i in range(3):
            _java(base / f"uriage/{g}{i}.java", f"{g}{i}", f"new {g}{(i + 1) % 3}();")
    files = [str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*.java")]

    assignment, deps = split_modules(tmp_path, files, GraphBuilder(tmp_path)._determine_module_name)

    mods = {}
    for f, m in assignment.items():
        mods.setdefault(m, set()).add(Path(f).stem)
    assert mods["juchu"] == {"JuchuService", "JuchuDao"} and mods["zaiko"] == {"ZaikoCheck"}
    uriage = sorted(sorted(v) for k, v in mods.items() if k.startswith("uriage_"))
    assert uriage == [["Alpha0", "Alpha1", "Alpha2"], ["Bravo0", "Bravo1", "Bravo2"]]  # Louvain kept groups whole
    assert all(len(v) <= 4 for v in mods.values()) and len(assignment) == len(files)  # every file, none too big
    assert deps["juchu"] == {"zaiko"}


def test_graph_keeps_every_module(tmp_path):
    for m in range(20):
        _java(tmp_path / f"mod{m:02d}" / "Svc.java", f"Svc{m}")
    assert len(GraphBuilder(root_dir=tmp_path).build()["modules"]) == 20  # used to be cut to 15 silently


def test_build_order_puts_dependencies_first_and_keeps_cycles_together():
    order = build_order(["app", "billing", "tax", "a", "b"], {"app": {"billing"}, "billing": {"tax"}, "a": {"b"}, "b": {"a"}})
    assert order.index("tax") < order.index("billing") < order.index("app")
    assert abs(order.index("a") - order.index("b")) == 1


FAKE_CHUNK_EXTRACTOR = '''
import json, re, sys
src = sys.stdin.read()
files = sorted(set(re.findall(r"=== (\\S+) ===", src)))
rules = [{"id": "R1", "text": "rule from " + f, "source": f + ":1"} for f in files]
print(json.dumps({"structured_output": {"interface": [], "rules": rules, "questions": []}}))
'''


def test_rule_extraction_reads_every_file_in_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(extractor, "MAX_SOURCE_CHARS", 400)
    names = []
    for i in range(6):
        rel = f"mod/F{i}.java"
        (tmp_path / "mod").mkdir(exist_ok=True)
        (tmp_path / rel).write_text("\n".join(f"line {n} of F{i}" for n in range(1, 30)), encoding="utf-8")
        names.append(rel)
    chunks = extractor.numbered_chunks(tmp_path, names)
    assert len(chunks) > 1 and all(len(c) <= 400 + 40 for c in chunks)
    assert sum(c.count("| line") for c in chunks) == 6 * 29  # no line dropped
    assert "   29| line 29 of F0" in "".join(chunks)  # real line numbers kept across a split file

    script = tmp_path / "ex.py"
    script.write_text(FAKE_CHUNK_EXTRACTOR, encoding="utf-8")
    found = asyncio.run(extractor.extract_rules("mod", tmp_path, names, [("fake", [sys.executable, str(script)], True)], tmp_path))
    assert found["chunks"] == len(chunks)
    assert {r["text"] for r in found["rules"]} >= {f"rule from mod/F{i}.java" for i in range(6)}
    assert [r["id"] for r in found["rules"]] == [f"R{n}" for n in range(1, len(found["rules"]) + 1)]


def test_prompt_tells_agent_to_reuse_migrated_dependencies(tmp_path):
    spec = {"module": "tax", "facts": {}, "interface": [{"name": "calc_tax", "params": ["amount"]}], "rules": []}
    save_spec(spec_json_path(tmp_path, "tax"), spec)
    note = AsyncPipelineRunner._dependency_note("juchu", {"juchu": {"tax", "zaiko"}}, tmp_path, [{"module": "tax", "status": "MERGED"}])
    assert "`tax` is already migrated" in note and "from tax import calc_tax(amount)" in note
    assert "`zaiko` is NOT migrated yet" in note
    assert json.loads(spec_json_path(tmp_path, "tax").read_text(encoding="utf-8"))["module"] == "tax"


def test_small_maven_repo_gets_package_names_not_main(tmp_path):
    base = tmp_path / "src/main/java/jp/co/acme"
    _java(base / "juchu/JuchuService.java", "JuchuService", "new ZeiritsuService();")
    _java(base / "zeikin/ZeiritsuService.java", "ZeiritsuService")
    modules = GraphBuilder(root_dir=tmp_path).build()["modules"]
    assert set(modules) == {"juchu", "zeikin"}
    assert modules["juchu"]["dependencies"] == ["zeikin"]


def test_extraction_prompt_carries_dependency_specs(tmp_path):
    (tmp_path / "juchu").mkdir()
    (tmp_path / "juchu" / "J.java").write_text("class J { int run() { return Zei.calc(1); } }", encoding="utf-8")
    script = tmp_path / "ex.py"
    script.write_text(
        "import json, sys\nsrc = sys.stdin.read()\n"
        "ok = 'calc_zei(kingaku)' in src and 'Modules this one calls' in src\n"
        "print(json.dumps({'structured_output': {'interface': [], 'rules': [{'id': 'R1', 'text': 'ctx' if ok else 'no ctx', 'source': 'juchu/J.java:1'}], 'questions': []}}))\n",
        encoding="utf-8",
    )
    save_spec(spec_json_path(tmp_path, "zeikin"), {"module": "zeikin", "facts": {}, "rules": [{"text": "10% tax"}],
                                                   "interface": [{"name": "calc_zei", "params": ["kingaku"]}]})
    ctx = AsyncPipelineRunner._dependency_context("juchu", {"juchu": {"zeikin"}}, tmp_path)
    found = asyncio.run(extractor.extract_rules("juchu", tmp_path, ["juchu/J.java"],
                                                [("fake", [sys.executable, str(script)], True)], tmp_path, dependency_context=ctx))
    assert found["rules"][0]["text"] == "ctx" and "10% tax" in ctx


DEP_EXTRACTOR = '''
import json, sys
sys.stdin.read()
print(json.dumps({"structured_output": {"interface": [], "rules": [{"id": "R1", "text": "r", "source": "x"}], "questions": []}}))
'''
DEP_CODER = r'''
import pathlib, sys
prompt = sys.argv[sys.argv.index("-p") + 1]
log = pathlib.Path(sys.argv[1])
mod = "zeikin" if "module 'zeikin'" in prompt else "juchu"
with log.open("a", encoding="utf-8") as f:
    f.write(mod + "\n")
d = pathlib.Path(mod); (d / "tests").mkdir(parents=True, exist_ok=True)
(d / "service.py").write_text("def f(x):\n    return eval('x')\n", encoding="utf-8")  # always fails the gate
(d / "tests" / "test_s.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
'''


def test_dependent_module_is_not_built_on_a_failed_dependency(tmp_path):
    import os
    import shutil
    import stat
    import uuid
    project = f"zz_dep_{uuid.uuid4().hex[:6]}"
    root = Path(__file__).resolve().parents[2]
    base = tmp_path / "legacy" / "src/main/java/jp/co/acme"
    _java(base / "juchu/JuchuService.java", "JuchuService", "new ZeiritsuService();")
    _java(base / "zeikin/ZeiritsuService.java", "ZeiritsuService")
    (tmp_path / "ex.py").write_text(DEP_EXTRACTOR, encoding="utf-8")
    (tmp_path / "coder.py").write_text(DEP_CODER, encoding="utf-8")
    log = tmp_path / "calls.log"
    runner = AsyncPipelineRunner(root)
    runner.rule_extractors = [("fake", [sys.executable, str(tmp_path / "ex.py")], True)]
    runner.agents = [("fake", [sys.executable, str(tmp_path / "coder.py"), str(log)])]
    from engine.spec_generator.spec_store import approve
    try:
        run = lambda: asyncio.run(runner.run(repo_source=str(tmp_path / "legacy"), project_name=project, target_stack="python"))
        run()  # specs drafted
        for m in ("juchu", "zeikin"):
            approve(root / "specs" / project / "modules", m, "tester")
        res = run()
        assert res["status"] == "needs_human_review"
        states = {r["module"]: r["status"] for r in res["needs_review"]}
        assert states == {"zeikin": "NEEDS_HUMAN_REVIEW", "juchu": "BLOCKED"}
        assert set(log.read_text(encoding="utf-8").split()) == {"zeikin"}  # the agent never touched juchu
    finally:
        for d in (root / "specs" / project, root / "repos" / project, root / "outputs" / f"{project}_clone",
                  root / "outputs" / ".worktrees" / f"{project}_clone"):
            if d.exists():
                shutil.rmtree(d, onerror=lambda fn, p, _: (os.chmod(p, stat.S_IWRITE), fn(p)))


def test_odoo_addons_get_named_modules_orm_tables_and_skip_tests(tmp_path, monkeypatch):
    monkeypatch.setattr(splitter, "MAX_MODULE_FILES", 2)
    addon = tmp_path / "addons" / "sale_x"
    (addon / "models").mkdir(parents=True)
    (addon / "wizard").mkdir()
    (addon / "tests").mkdir()
    (addon / "static" / "src").mkdir(parents=True)
    (addon / "__manifest__.py").write_text("{'name': 'Sale X', 'depends': ['sale']}", encoding="utf-8")
    (addon / "models" / "order.py").write_text(
        "from odoo import fields, models\n\n\nclass Order(models.Model):\n    _name = 'x.order'\n"
        "    amount = fields.Float()\n    partner_id = fields.Many2one('res.partner')\n", encoding="utf-8")
    (addon / "models" / "line.py").write_text(
        "from odoo import fields, models\n\n\nclass Line(models.Model):\n    _name = 'x.order.line'\n"
        "    qty = fields.Integer()\n", encoding="utf-8")
    (addon / "wizard" / "confirm.py").write_text("def confirm(order):\n    return order\n", encoding="utf-8")
    (addon / "tests" / "test_order.py").write_text("def test_it():\n    assert True\n", encoding="utf-8")
    (addon / "static" / "src" / "widget.js").write_text("export function w() { return 1; }\n", encoding="utf-8")

    g = GraphBuilder(root_dir=tmp_path).build()
    mods = g["modules"]
    assert set(mods) == {"sale_x_models", "sale_x_wizard", "sale_x_core"}  # never bare "models" / "models_1"
    assert set(mods["sale_x_models"]["tables_accessed"]) == {"x_order", "x_order_line"}  # ORM, not SQL
    assert g["skipped_sources"] == {"tests": 1, "frontend assets": 1}
    assert not any("tests" in f for m in mods.values() for f in m["files"])


def test_split_report_flags_coverage_deps_and_cost(tmp_path):
    from engine.core.split_report import split_report
    for name, deps, model in (("base_x", [], "x.base"), ("sale_y", ["base_x"], "y.sale")):
        addon = tmp_path / "addons" / name
        (addon / "models").mkdir(parents=True)
        (addon / "views").mkdir()
        (addon / "__manifest__.py").write_text(repr({"name": name, "depends": deps}), encoding="utf-8")
        (addon / "models" / f"{name}.py").write_text(
            f"from odoo import fields, models\n\n\nclass M(models.Model):\n    _name = '{model}'\n    v = fields.Float()\n", encoding="utf-8")
        (addon / "views" / "view.xml").write_text("<odoo/>", encoding="utf-8")
    r = split_report(tmp_path)
    assert r["mixed_modules"] == [] and r["tables"] == 2
    assert r["unscanned_by_type"][".xml"] == 2  # views/security are named as a gap, not silently ignored
    assert r["extraction_calls_total"] == len(r["modules"])  # one AI call per small module
    sale = next(d for d in r["dependency_check"] if d["unit"] == "sale_y")
    assert sale["declared"] == ["base_x"]


def test_bounded_context_gate_blocks_circular_dependency_before_stage4(tmp_path):
    import os
    import shutil
    import stat
    import uuid

    from engine.core.split_report import split_report
    from engine.spec_generator.spec_store import approve

    project = f"zz_cyc_{uuid.uuid4().hex[:6]}"
    root = Path(__file__).resolve().parents[2]
    base = tmp_path / "legacy" / "src/main/java/jp/co/acme"
    _java(base / "alpha/AlphaSvc.java", "AlphaSvc", "new BetaSvc();")
    _java(base / "beta/BetaSvc.java", "BetaSvc", "new AlphaSvc();")
    _java(base / "leaf/LeafSvc.java", "LeafSvc")

    rep = split_report(tmp_path / "legacy")
    assert rep["dag_clean"] is False
    assert rep["cycle_groups"] == [["alpha", "beta"]]
    assert rep["dag_clean_modules"] == ["leaf"]

    (tmp_path / "ex.py").write_text(DEP_EXTRACTOR, encoding="utf-8")
    coder_log = tmp_path / "coder_calls.log"
    (tmp_path / "coder.py").write_text(
        "import pathlib, sys\n"
        "prompt = sys.argv[sys.argv.index('-p') + 1]\n"
        "log = pathlib.Path(sys.argv[1])\n"
        "for name in ('alpha', 'beta', 'leaf'):\n"
        "    if f\"module '{name}'\" in prompt:\n"
        "        log.write_text((log.read_text() if log.exists() else '') + name + '\\n')\n"
        "        d = pathlib.Path(name); (d / 'tests').mkdir(parents=True, exist_ok=True)\n"
        "        (d / 'service.py').write_text('def ok():\\n    return 1\\n', encoding='utf-8')\n"
        "        (d / 'tests' / 'test_ok.py').write_text('from ' + name + '.service import ok\\n\\ndef test_o():\\n    assert ok() == 1\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    runner = AsyncPipelineRunner(root)
    runner.rule_extractors = [("fake", [sys.executable, str(tmp_path / "ex.py")], True)]
    runner.agents = [("fake", [sys.executable, str(tmp_path / "coder.py"), str(coder_log)])]
    try:
        asyncio.run(runner.run(repo_source=str(tmp_path / "legacy"), project_name=project, target_stack="python"))
        for m in ("alpha", "beta", "leaf"):
            approve(root / "specs" / project / "modules", m, "tester")
        res = asyncio.run(runner.run(repo_source=str(tmp_path / "legacy"), project_name=project, target_stack="python"))
        assert res["status"] == "needs_human_review"
        states = {r["module"]: r["status"] for r in res["needs_review"]}
        assert states == {"alpha": "BLOCKED_CYCLE", "beta": "BLOCKED_CYCLE"}
        assert coder_log.read_text(encoding="utf-8").split() == ["leaf"]  # AI agent never spawned for cyclic modules
        assert (root / "specs" / project / "output" / f"{project}_clone" / "leaf" / "service.py").exists()
        # --module narrows the run to one module but must not hide its cycle peers from the gate.
        res = asyncio.run(runner.run(repo_source=str(tmp_path / "legacy"), project_name=project,
                                     target_stack="python", target_module="alpha"))
        assert {r["module"]: r["status"] for r in res["needs_review"]} == {"alpha": "BLOCKED_CYCLE"}
        assert coder_log.read_text(encoding="utf-8").split() == ["leaf"]
    finally:
        for d in (root / "specs" / project, root / "repos" / project):
            if d.exists():
                shutil.rmtree(d, onerror=lambda fn, p, _: (os.chmod(p, stat.S_IWRITE), fn(p)))
