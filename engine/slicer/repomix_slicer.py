"""
Repomix Slicer
Reads architecture_graph.json and slices the codebase into compact, domain-isolated
Repomix XML packages (Feature Slices) rather than packing the entire repository into one giant file.
100% token-free local processing.
"""

from pathlib import Path
from typing import Any, Dict, List, Optional
import json
import subprocess
import xml.sax.saxutils as saxutils


class RepomixSlicer:
    def __init__(self, root_dir: Path, output_dir: Path):
        self.root_dir = root_dir
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def slice_from_graph(self, graph_file: Path, target_modules: Optional[List[str]] = None) -> List[Path]:
        """Generate XML slice files for modules defined in the architecture graph."""
        if not graph_file.exists():
            raise FileNotFoundError(f"Graph file not found: {graph_file}")

        graph_data = json.loads(graph_file.read_text(encoding="utf-8"))
        modules = graph_data.get("modules", {})
        database_schema = graph_data.get("database", {})
        generated_slices = []

        if target_modules:
            target_set = {m.lower().strip() for m in target_modules if m.strip()}
            modules_to_slice = {k: v for k, v in modules.items() if k.lower() in target_set}
            if not modules_to_slice:
                for tm in target_modules:
                    modules_to_slice[tm] = modules.get(tm, {"files": [], "functions": [], "path": f"addons/{tm}"})
        else:
            # If repo has too many modules (e.g. Odoo with 644 addons), focus on core ERP modules to prevent freeze
            if len(modules) > 15:
                core_odoo_mods = ["sale", "account", "crm", "stock", "purchase"]
                modules_to_slice = {k: v for k, v in modules.items() if k in core_odoo_mods}
                if not modules_to_slice:
                    modules_to_slice = dict(list(modules.items())[:5])
            else:
                modules_to_slice = modules

        for module_name, mod_info in modules_to_slice.items():
            slice_path = self._generate_module_slice(module_name, mod_info, database_schema)
            generated_slices.append(slice_path)

        return generated_slices

    def _generate_module_slice(
        self, module_name: str, mod_info: Dict[str, Any], database_schema: Dict[str, Any]
    ) -> Path:
        """Create a targeted Repomix XML file containing only this module's context."""
        slice_file = self.output_dir / f"slice_{module_name}.xml"
        
        # Collect relevant tables
        accessed_tables = mod_info.get("tables_accessed", [])
        relevant_ddl = []
        for tbl in accessed_tables:
            if tbl in database_schema.get("tables", {}):
                relevant_ddl.append(database_schema["tables"][tbl].get("raw_sql", ""))

        lines = [
            f'<?xml version="1.0" encoding="UTF-8"?>',
            f'<repomix_slice module="{module_name}" version="1.0">',
            f'  <metadata>',
            f'    <module_name>{saxutils.escape(module_name)}</module_name>',
            f'    <files_count>{len(mod_info.get("files", []))}</files_count>',
            f'    <functions>{saxutils.escape(", ".join([f["name"] if isinstance(f, dict) else str(f) for f in mod_info.get("functions", [])[:30]]))}</functions>',
            f'    <accessed_tables>{saxutils.escape(", ".join(accessed_tables))}</accessed_tables>',
            f'    <dead_code_candidates>{saxutils.escape(", ".join(mod_info.get("dead_code_candidates", [])))}</dead_code_candidates>',
            f'    <dependencies>{saxutils.escape(", ".join(mod_info.get("depends", mod_info.get("dependencies", []))))}</dependencies>',
            f'  </metadata>',
        ]

        # Add Database Schema excerpt
        if relevant_ddl:
            lines.append("  <database_context>")
            for ddl in relevant_ddl:
                if ddl:
                    lines.append(f"    <ddl><![CDATA[\n{ddl}\n    ]]></ddl>")
            lines.append("  </database_context>")

        # Add Source Files (limit to top 20 most relevant files, max 50KB per file)
        lines.append("  <files>")
        included_files = mod_info.get("files", [])
        if not included_files:
            mod_path_str = mod_info.get("path", f"addons/{module_name}")
            mod_dir = self.root_dir / mod_path_str
            if not mod_dir.exists():
                mod_dir = self.root_dir / "addons" / module_name
            if mod_dir.exists():
                included_files = [
                    str(p.relative_to(self.root_dir))
                    for p in mod_dir.rglob("*.py")
                    if p.is_file() and "tests" not in p.parts
                ][:20]

        for rel_file in included_files[:20]:
            full_path = self.root_dir / rel_file
            if full_path.exists() and full_path.is_file():
                try:
                    if full_path.stat().st_size > 500 * 1024:
                        continue
                    content = full_path.read_text(encoding="utf-8", errors="replace")
                    if len(content) > 40000:
                        content = content[:40000] + "\n\n// ... [TRUNCATED FOR COMPACT REPOMIX CONTEXT]"
                    lines.append(f'    <file path="{saxutils.escape(str(rel_file))}"><![CDATA[')
                    lines.append(content)
                    lines.append("    ]]></file>")
                except Exception:
                    pass
        lines.append("  </files>")
        lines.append("</repomix_slice>")

        slice_file.write_text("\n".join(lines), encoding="utf-8")
        return slice_file

    def slice_with_repomix_cli(self, module_name: str, include_globs: List[str]) -> Optional[Path]:
        """Optional native repomix CLI runner with targeted globs."""
        out_file = self.output_dir / f"slice_{module_name}.xml"
        globs = ",".join(include_globs)
        cmd = [
            "npx",
            "repomix",
            "--style",
            "xml",
            "--include",
            globs,
            "-o",
            str(out_file),
            "--parsable-style",
        ]
        try:
            res = subprocess.run(cmd, cwd=str(self.root_dir), capture_output=True, text=True, timeout=30)
            if res.returncode == 0 and out_file.exists():
                return out_file
        except Exception:
            pass
        return None
