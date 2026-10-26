import pytest
from pathlib import Path
import json
from slicer.repomix_slicer import RepomixSlicer

def test_repomix_slicer(tmp_path):
    root_dir = tmp_path / "code"
    root_dir.mkdir()
    (root_dir / "auth.py").write_text("def login(): pass")

    graph_file = tmp_path / "architecture_graph.json"
    graph_data = {
        "modules": {
            "auth": {
                "name": "auth",
                "files": ["auth.py"],
                "functions": ["login"],
                "tables_accessed": ["users"],
                "dead_code_candidates": [],
                "dependencies": []
            }
        },
        "database": {
            "tables": {
                "users": {
                    "raw_sql": "CREATE TABLE users (id INT, username TEXT);"
                }
            }
        }
    }
    graph_file.write_text(json.dumps(graph_data))

    slices_dir = tmp_path / "slices"
    slicer = RepomixSlicer(root_dir=root_dir, output_dir=slices_dir)
    generated = slicer.slice_from_graph(graph_file)

    assert len(generated) == 1
    slice_file = generated[0]
    assert slice_file.exists()
    content = slice_file.read_text()
    assert '<repomix_slice module="auth"' in content
    assert '<file path="auth.py">' in content
    assert 'CREATE TABLE users' in content
