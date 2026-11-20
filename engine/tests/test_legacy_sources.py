import json
from pathlib import Path

from engine.core.graph_builder import GraphBuilder
from engine.core.source_text import decode_source
from engine.slicer.repomix_slicer import RepomixSlicer

JAVA_SJIS = (
    "package jp.co.example.juchu;\n"
    "import java.util.List;\n"
    "// 受注処理サービス\n"
    "public class JuchuService {\n"
    "    public int calcTotal(int qty, int price) {\n"
    "        if (qty < 0) { throw new IllegalArgumentException(\"数量エラー\"); }\n"
    "        return qty * price;\n"
    "    }\n"
    "}\n"
)
COBOL_EUC = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. URIAGE01.\n"
    "      * 売上集計バッチ\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PROC.\n"
    "           PERFORM CALC-TAX.\n"
    "           STOP RUN.\n"
    "       CALC-TAX.\n"
    "           COMPUTE ZEI = KINGAKU * 0.1.\n"
)
VB6 = (
    "Attribute VB_Name = \"ZaikoModule\"\n"
    "' 在庫引当\n"
    "Public Function HikiateZaiko(ByVal qty As Long) As Boolean\n"
    "    HikiateZaiko = qty > 0\n"
    "End Function\n"
    "Private Sub Form_Load()\n"
    "End Sub\n"
)
PLSQL = (
    "CREATE OR REPLACE PACKAGE BODY pkg_seikyu AS\n"
    "  PROCEDURE close_month(p_ym IN VARCHAR2) IS\n"
    "  BEGIN\n"
    "    UPDATE seikyu SET status = 'CLOSED' WHERE ym = p_ym;\n"
    "  END;\n"
    "END pkg_seikyu;\n"
)


def _legacy_repo(root: Path) -> Path:
    files = {
        "juchu/JuchuService.java": JAVA_SJIS.encode("cp932"),
        "uriage/URIAGE01.cbl": COBOL_EUC.encode("euc_jp"),
        "zaiko/Zaiko.bas": VB6.encode("cp932"),
        "seikyu/pkg_seikyu.pkb": PLSQL.encode("utf-8"),
        "addons/sale_commission/models/commission.py": (
            b"from odoo import models\n\n\nclass SaleCommission(models.Model):\n"
            b"    _name = 'sale.commission'\n\n    def action_pay(self):\n        return True\n"
        ),
    }
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def test_decode_japanese_legacy_encodings():
    text = "受注処理と売上集計"
    assert decode_source(text.encode("cp932")) == text
    assert decode_source(text.encode("euc_jp")) == text
    assert decode_source(text.encode("utf-8")) == text


def test_scans_japanese_legacy_stacks_and_custom_addons(tmp_path):
    repo = _legacy_repo(tmp_path / "repo")
    graph = GraphBuilder(root_dir=repo).build()
    modules = graph["modules"]

    def fns(mod):
        return {f["name"] if isinstance(f, dict) else f for f in modules[mod]["functions"]}

    assert {"juchu", "uriage", "zaiko", "seikyu", "sale_commission"} <= set(modules)
    assert "calcTotal" in fns("juchu")
    assert {"MAIN-PROC", "CALC-TAX"} <= fns("uriage")
    assert {"HikiateZaiko", "Form_Load"} <= fns("zaiko")
    assert "close_month" in fns("seikyu")
    assert "action_pay" in fns("sale_commission")  # custom addon was ignored before (only 5 core ERP addons)

    graph_file = tmp_path / "graph.json"
    graph_file.write_text(json.dumps(graph, ensure_ascii=False, default=list), encoding="utf-8")
    slices = RepomixSlicer(root_dir=repo, output_dir=tmp_path / "slices").slice_from_graph(graph_file)
    by_name = {s.stem: s.read_text(encoding="utf-8") for s in slices}
    assert "受注処理サービス" in by_name["slice_juchu"]  # Shift_JIS decoded, not mojibake
    assert "売上集計バッチ" in by_name["slice_uriage"]  # EUC-JP decoded
