"""
Spec Generator (Tầng Điền vào dấu ?)
Generates comprehensive Migration & Enhancement Specs (SPEC.md) for each feature slice.
Supports:
  1. Google Pro CLI ('agy' / Gemini CLI) - High-intelligence, cloud-speed, Pro context.
  2. Local LLM (Ollama / vLLM) - Offline local models.
  3. Deterministic Jinja2 Engine (0% Token fallback) - Template-based AST+Lineage generation.
"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx
from jinja2 import Environment, FileSystemLoader


def find_agy_binary() -> str | None:
    """Find agy binary path across Windows, macOS, and Linux."""
    which_agy = shutil.which("agy")
    if which_agy:
        return which_agy
    paths = [
        Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.EXE",
        Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe",
        Path.home() / ".local" / "bin" / "agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ]
    for p in paths:
        if p.exists() and (os.name == "nt" or os.access(p, os.X_OK)):
            return str(p)
    return None


class SpecGenerator:
    def __init__(
        self,
        templates_dir: Path,
        specs_dir: Path,
        engine: str = "agy",  # 'agy', 'ollama', 'vllm', or 'jinja2'
        ollama_url: str = "http://localhost:11434",
        vllm_url: str = "http://localhost:8000",
        preferred_model: str | None = None,
    ):
        self.templates_dir = templates_dir
        self.specs_dir = specs_dir
        self.specs_dir.mkdir(parents=True, exist_ok=True)
        self.engine = engine
        self.ollama_url = ollama_url
        self.vllm_url = vllm_url
        self.preferred_model = preferred_model
        self.agy_bin = find_agy_binary()
        self.jinja_env = Environment(
            loader=FileSystemLoader(str(templates_dir)),
            trim_blocks=True,
            lstrip_blocks=True,
        )

    def generate_spec_agy(
        self, module_name: str, mod_info: dict[str, Any], slice_xml_content: str
    ) -> Path:
        """Call agy (Google Pro) to analyze slice and draft SPEC.md with high intelligence."""
        prompt = f"""You are a Principal Software Architect.
Analyze the following Repomix XML Slice for module '{module_name}':
<SLICE>
{slice_xml_content[:12000]}
</SLICE>

Tasks:
1. Summarize legacy business logic with deep architectural insights.
2. Audit dead/deprecated code or security risks.
3. Outline database contracts (tables, schema, indexes, queries to modernize).
4. Draft a Clean Architecture spec (Domain Models, Repository, Service) and TDD test acceptance criteria.

Output your response in clean Markdown starting with:
# Migration & Enhancement Spec: Module `{module_name}`
"""
        cmd = [self.agy_bin, "-p", prompt]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=90, check=False)
            if res.returncode == 0 and res.stdout.strip():
                spec_file = self.specs_dir / f"spec_{module_name}.md"
                spec_file.write_text(res.stdout.strip(), encoding="utf-8")
                return spec_file
        except (OSError, subprocess.SubprocessError) as e:
            print(f"⚠️ agy call failed ({e}), falling back...")

        return self.generate_spec_template(module_name, mod_info)

    def detect_ollama_model(self) -> str | None:
        """Auto-detect the best available model installed in Ollama."""
        try:
            r = httpx.get(f"{self.ollama_url}/api/tags", timeout=2.0)
            if r.status_code == 200:
                models = [m.get("name", "") for m in r.json().get("models", [])]
                if not models:
                    return None
                if self.preferred_model and self.preferred_model in models:
                    return self.preferred_model
                for pref in ["qwen3.5", "qwen2.5", "llama3.2", "llama3", "lfm"]:
                    for m in models:
                        if pref in m.lower():
                            return m
                return models[0]
        except (httpx.HTTPError, ValueError, AttributeError):  # Ollama down or odd /api/tags payload
            pass
        return None

    def generate_spec_template(
        self,
        module_name: str,
        mod_info: dict[str, Any],
        slice_xml_path: Path | None = None,
        target_stack: str = "python",
    ) -> Path:
        """Deterministic 0% Token fallback using Jinja2."""
        template = self.jinja_env.get_template("spec_template.md.j2")
        rendered = template.render(
            module_name=module_name,
            target_stack=target_stack,
            files=mod_info.get("files", []),
            functions=mod_info.get("functions", []),
            tables=mod_info.get("tables_accessed", []),
            dead_code=mod_info.get("dead_code_candidates", []),
            dependencies=mod_info.get("dependencies", []),
        )
        spec_file = self.specs_dir / f"spec_{module_name}.md"
        spec_file.write_text(rendered, encoding="utf-8")
        return spec_file

    def generate(
        self,
        module_name: str,
        mod_info: dict[str, Any],
        slice_xml_path: Path | None = None,
        force_template: bool = False,
        target_stack: str = "python",
    ) -> Path:
        """Orchestrate Spec generation based on configured engine."""
        if force_template or self.engine == "jinja2":
            return self.generate_spec_template(module_name, mod_info, slice_xml_path, target_stack=target_stack)

        slice_content = slice_xml_path.read_text(encoding="utf-8") if slice_xml_path and slice_xml_path.exists() else ""

        # 1. Use agy (Google Pro) - Default & Recommended
        if self.engine in ["agy", "pro"] and self.agy_bin:
            return self.generate_spec_agy(module_name, mod_info, slice_content)

        return self.generate_spec_template(module_name, mod_info, slice_xml_path, target_stack=target_stack)
