import pytest
from pathlib import Path
from spec_generator.generator import SpecGenerator

def test_spec_generator_jinja(tmp_path):
    templates_dir = Path("spec_generator/templates")
    specs_dir = tmp_path / "specs"

    generator = SpecGenerator(templates_dir=templates_dir, specs_dir=specs_dir)
    mod_info = {
        "files": ["legacy_auth.py"],
        "functions": ["login", "register", "unused_ldap"],
        "tables_accessed": ["users"],
        "dead_code_candidates": ["unused_ldap"],
        "dependencies": ["database"],
    }

    spec_file = generator.generate_spec_template("auth", mod_info)
    assert spec_file.exists()
    content = spec_file.read_text()

    assert "# Migration & Enhancement Spec: Module `auth`" in content
    assert "unused_ldap" in content
    assert "users" in content
    assert "Clean Architecture" in content
