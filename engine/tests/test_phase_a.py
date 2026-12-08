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
    assert deps["juchu"] == {"zaiko": 1}  # module -> {dependency: file references behind it}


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


def test_false_cycles_are_cut_by_manifest_and_inherit_proof_and_merged_back(tmp_path):
    from engine.core.module_splitter import (
        find_packages,
        known_unit_deps,
        resolve_false_cycles,
    )

    def addon(name: str, depends: list[str], body: str) -> None:
        d = tmp_path / "addons" / name
        d.mkdir(parents=True)
        (d / "__manifest__.py").write_text(f"{{'name': '{name}', 'depends': {depends!r}}}", encoding="utf-8")
        (d / "models.py").write_text(body, encoding="utf-8")

    addon("acct", [], "class Move:\n    _name = 'acct.move'\n")
    # 'shop' declares a dependency on an addon that is not in the repo; only _inherit proves shop -> acct.
    addon("shop", ["missing_payment"], "class Move:\n    _inherit = 'acct.move'\n")
    addon("misc", [], "class Thing:\n    _name = 'misc.thing'\n")
    files_by_unit = {u: [f"addons/{u}/models.py"] for u in ("acct", "shop", "misc")}
    known = known_unit_deps(tmp_path, files_by_unit, find_packages(tmp_path))
    assert known["shop"] == {"missing_payment", "acct"}

    unit_of = {"acct_1": "acct", "acct_2": "acct", "shop": "shop", "misc": "misc", "pkg_a": "src", "pkg_b": "src"}
    deps = {
        "acct_1": {"acct_2", "shop"},  # acct -> shop is a name guess against the proven shop -> acct
        "acct_2": {"acct_1", "misc"},  # cycle inside one addon (our size split) + an unproven cross-addon guess
        "shop": {"acct_1"},
        "misc": set(),
        "pkg_a": {"pkg_b"},  # a real cycle between packages under a generic root: left for the engineer
        "pkg_b": {"pkg_a"},
    }
    sizes = dict.fromkeys(deps, 1)
    merged, dropped = resolve_false_cycles({m: set(d) for m, d in deps.items()}, unit_of, known, sizes)
    assert {(d["from"], d["to"]) for d in dropped} == {("acct_1", "shop"), ("acct_2", "misc")}
    assert "would close a cycle" in next(d["reason"] for d in dropped if d["to"] == "shop")
    assert merged == {"acct_1": "acct", "acct_2": "acct"}
    # Too big to merge (a Rails app/ whose layers all use each other): stays a blocked cycle for the engineer.
    merged, _ = resolve_false_cycles({m: set(d) for m, d in deps.items()}, unit_of, known, {**sizes, "acct_1": 500})
    assert merged == {}


def test_packages_and_declared_deps_are_read_from_every_ecosystem(tmp_path):
    from engine.core.graph_builder import GraphBuilder
    from engine.core.module_splitter import find_packages

    def put(rel: str, text: str) -> None:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")

    put("pom.xml", "<project><artifactId>root</artifactId></project>")  # repo root: never a unit
    put("billing/pom.xml", "<project><parent><artifactId>root</artifactId></parent><artifactId>billing</artifactId>"
        "<dependencies><dependency><groupId>x</groupId><artifactId>core-lib</artifactId></dependency></dependencies></project>")
    put("core/build.gradle.kts", 'dependencies { implementation(project(":shared")) }')
    put("crates/pay/Cargo.toml", '[package]\nname = "pay"\n[dependencies]\nledger = { path = "../ledger" }\n')
    put("svc/go.mod", "module example.com/svc\n\nrequire (\n\texample.com/auth v1.2.0\n)\n")
    put("web/Web.csproj", '<Project><ItemGroup><ProjectReference Include="..\\Domain\\Domain.csproj" /></ItemGroup></Project>')
    put("packages/ui/package.json", '{"name": "@acme/ui", "dependencies": {"@acme/core": "workspace:*"}}')
    put("engines/chat/chat.gemspec", 'Gem::Specification.new do |s|\n  s.name = "chat"\n  s.add_dependency "users"\nend\n')
    put("packages/ui/node_modules/x/package.json", '{"name": "x"}')  # dependencies of the repo are not units
    pk = find_packages(tmp_path, {"node_modules"})
    assert pk == {
        "billing": ("billing", ["core-lib"]), "core": ("core", ["shared"]), "crates/pay": ("pay", ["ledger"]),
        "svc": ("example.com/svc", ["example.com/auth"]), "web": ("Web", ["Domain"]),
        "packages/ui": ("@acme/ui", ["@acme/core"]), "engines/chat": ("chat", ["users"]),
    }
    gb = GraphBuilder(tmp_path)
    gb.packages = pk
    assert gb._determine_module_name(Path("packages/ui/src/Button.tsx")) == "acme_ui"
    assert gb._determine_module_name(Path("crates/pay/src/lib.rs")) == "pay"


def test_ruby_vue_go_rust_kotlin_are_scanned(tmp_path):
    from engine.core.tree_sitter_scanner import TreeSitterScanner
    sources = {
        "a.rb": "class Conversation < ApplicationRecord\n  def self.open?\n  end\n  def assign!(agent)\n  end\nend\n",
        "b.vue": "<script>\nexport default {\n  name: 'ChatList',\n  methods: {\n    fetchChats(page) {\n"
                 "      if (page) {\n      }\n    },\n  },\n};\nconst load = async (id) => {\n};\n</script>\n",
        "c.go": "type Order struct{}\nfunc (o *Order) Total() int {\n}\nfunc main() {}\n",
        "d.rs": "pub struct Ledger;\npub async fn post_entry() {}\n",
        "e.kt": "class Invoice {\n    suspend fun issue() {}\n}\n",
    }
    names = {}
    for name, text in sources.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
        res = TreeSitterScanner().scan_file(tmp_path / name)
        names[name] = ([f["name"] for f in res["functions"]], res["classes"])
    assert names == {
        "a.rb": (["open?", "assign!"], ["Conversation"]), "b.vue": (["fetchChats", "load"], ["ChatList"]),
        "c.go": (["Total", "main"], ["Order"]), "d.rs": (["post_entry"], ["Ledger"]), "e.kt": (["issue"], ["Invoice"]),
    }


def test_layered_app_is_cut_by_business_domain_not_by_layer(tmp_path, monkeypatch):
    from engine.core.module_splitter import domain_of

    assert domain_of(("api", "v1", "accounts", "conversations", "messages_controller.rb")) == "conversation"
    assert domain_of(("modules", "inboxes", "index.js")) == "inbox"
    assert domain_of(("ContactImportJob.rb",)) == "contact"

    monkeypatch.setattr(splitter, "MAX_MODULE_FILES", 3)
    sources = {
        "app/models/conversation.rb": "class Conversation\nend\n",
        "app/controllers/api/v1/accounts/conversations_controller.rb": "Conversation.find(1)\n",
        "app/services/conversations/assign_service.rb": "Conversation.first\n",
        "app/models/contact.rb": "class Contact\nend\n",
        "app/controllers/api/v1/accounts/contacts_controller.rb": "Contact.find(1)\n",
        "app/jobs/contact_import_job.rb": "Contact.create\n",
    }
    for rel, text in sources.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    assignment, _ = split_modules(tmp_path, list(sources), GraphBuilder(tmp_path)._determine_module_name)
    mods: dict[str, set[str]] = {}
    for f, m in assignment.items():
        mods.setdefault(m, set()).add(Path(f).parts[1])  # the layer each file comes from
    assert mods == {"app_conversation": {"models", "controllers", "services"},
                    "app_contact": {"models", "controllers", "jobs"}}


def test_cut_suggestions_break_each_cycle_at_its_lightest_dependency():
    from engine.core.module_splitter import dependency_cycles, suggest_cuts

    deps = {"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}}
    refs = {("a", "b"): 10, ("b", "c"): 8, ("c", "a"): 1, ("d", "a"): 3}
    cuts = suggest_cuts(deps, refs)
    assert [(c["from"], c["to"], c["refs"]) for c in cuts] == [("c", "a", 1)]
    left = {m: ds - {c["to"] for c in cuts if c["from"] == m} for m, ds in deps.items()}
    assert dependency_cycles(sorted(left), left) == []


def test_cycle_cut_by_contract_builds_both_and_rewires_the_consumer(tmp_path):
    import os
    import shutil
    import stat
    import uuid

    from engine.pipeline_runner import latest_session
    from engine.spec_generator.spec_store import add_contracts, approve

    project = f"zz_ctr_{uuid.uuid4().hex[:6]}"
    root = Path(__file__).resolve().parents[2]
    base = tmp_path / "legacy" / "src/main/java/jp/co/acme"
    _java(base / "alpha/AlphaSvc.java", "AlphaSvc", "new BetaSvc();")
    _java(base / "beta/BetaSvc.java", "BetaSvc", "new AlphaSvc();")
    (tmp_path / "ex.py").write_text(DEP_EXTRACTOR, encoding="utf-8")
    coder_log = tmp_path / "coder_calls.log"
    (tmp_path / "coder.py").write_text(
        "import pathlib, sys\n"
        "prompt = sys.argv[sys.argv.index('-p') + 1]\n"
        "log = pathlib.Path(sys.argv[1])\n"
        "for name in ('alpha', 'beta'):\n"
        "    if f\"module '{name}'\" in prompt:\n"
        "        tag = 'contract' if 'Contract of `beta`' in prompt else 'real'\n"
        "        log.write_text((log.read_text() if log.exists() else '') + f'{name}:{tag}\\n')\n"
        "        d = pathlib.Path(name); (d / 'tests').mkdir(parents=True, exist_ok=True)\n"
        "        (d / 'service.py').write_text(f'def ok():\\n    return \"{tag}\"\\n', encoding='utf-8')\n"
        "        (d / 'tests' / f'test_{name}.py').write_text('from ' + name + '.service import ok\\n\\ndef test_o():\\n    assert ok()\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    runner = AsyncPipelineRunner(root)
    runner.rule_extractors = [("fake", [sys.executable, str(tmp_path / "ex.py")], True)]
    runner.agents = [("fake", [sys.executable, str(tmp_path / "coder.py"), str(coder_log)])]
    spec_root = root / "specs" / project
    try:
        asyncio.run(runner.run(repo_source=str(tmp_path / "legacy"), project_name=project, target_stack="python"))
        for m in ("alpha", "beta"):
            approve(spec_root / "modules", m, "tester")
        assert add_contracts(spec_root, [("alpha", "beta")], "tester") == 1
        asyncio.run(runner.run(repo_source=str(tmp_path / "legacy"), project_name=project, target_stack="python"))
        # alpha first against beta's contract, then beta (alpha is merged), then alpha again wired to the real beta.
        assert coder_log.read_text(encoding="utf-8").split() == ["alpha:contract", "beta:real", "alpha:real"]
        for m in ("alpha", "beta"):
            s = latest_session(spec_root, m)
            assert s["status"] == "MERGED" and not s.get("contracts"), m
    finally:
        for d in (spec_root, root / "repos" / project):
            if d.exists():
                shutil.rmtree(d, onerror=lambda fn, p, _: (os.chmod(p, stat.S_IWRITE), fn(p)))


def test_polyglot_reference_edges_do_not_cross_languages_and_parse_rails_schema(tmp_path):
    sources = {
        "db/schema.rb": (
            'ActiveRecord::Schema[7.1].define(version: 1) do\n'
            '  create_table "conversations" do |t|\n'
            '    t.bigint "account_id"\n'
            '    t.integer "status"\n'
            '  end\n'
            '  create_table "accounts" do |t|\n'
            '    t.string "name"\n'
            '  end\n'
            '  add_foreign_key "conversations", "accounts"\n'
            'end\n'
        ),
        "app/models/conversation.rb": "class Conversation < ApplicationRecord\n  # mentions MessageBanner\nend\n",
        "app/javascript/shared/MessageBanner.vue": "<template><div>Conversation</div></template><script>export default { name: 'MessageBanner' }</script>\n",
        "app/javascript/shared/specs/bannerFixtures.js": "export const fixture = {};\n",
        "app/javascript/shared/MessageBanner.story.vue": "<template><div/></template>\n",
    }
    for rel, text in sources.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")

    graph = GraphBuilder(tmp_path).build()
    assert set(graph["database"]["tables"]) == {"conversations", "accounts"}
    assert graph["database"]["relationships"] == [{"from_table": "conversations", "from_col": "account_id", "to_table": "accounts"}]
    assert graph["skipped_sources"].get("tests", 0) >= 1
    assert graph["skipped_sources"].get("stories/docs", 0) >= 1
    # Ruby files must NEVER gain a false dependency on Vue/JS modules by name matching.
    for mod, info in graph["modules"].items():
        if any(f.endswith(".rb") for f in info["files"]):
            for dep in info["dependencies"]:
                assert not all(f.endswith((".vue", ".js", ".ts")) for f in graph["modules"][dep]["files"]), f"{mod} -> {dep}"
    conv_mod = next(m for m, info in graph["modules"].items() if any("conversation.rb" in f for f in info["files"]))
    assert "conversations" in graph["modules"][conv_mod]["tables_accessed"]
