"""
Autonomous AI Migration & Enhancement Engine
Powered by Tree-sitter, SQLGlot, GitHub Spec Kit (SDD), and Google Pro agy CLI.
"""

import sys
from pathlib import Path

_engine_dir = Path(__file__).resolve().parent
for _sub in [_engine_dir, _engine_dir / "core", _engine_dir / "hooks", _engine_dir / "slicer", _engine_dir / "spec_generator", _engine_dir / "pipeline"]:
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))
