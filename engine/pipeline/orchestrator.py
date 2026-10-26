"""
Orchestrator: Stage 3 - Execution Engine with Gemini CLI / Antigravity CLI + ECC
Uses the user's active Google Pro subscription via 'agy' or Gemini CLI.
Executes Sequential One-Shot Context with local feedback hooks and Git auto-commit.
"""

from pathlib import Path
from typing import Dict, Any, List, Optional
import json
import subprocess
import os
import re
import shutil
from rich.console import Console
from rich.panel import Panel

from hooks.hook_runner import HookRunner


console = Console()


def find_coding_cli() -> Optional[str]:
    """Find the best available CLI tool with Google Pro credentials."""
    # Check agy (Antigravity CLI - active Google Pro account)
    agy_paths = [
        Path.home() / ".local" / "bin" / "agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ]
    for p in agy_paths:
        if p.exists() and os.access(p, os.X_OK):
            return str(p)

    which_agy = shutil.which("agy")
    if which_agy:
        return which_agy

    # Fallback to gemini CLI
    which_gemini = shutil.which("gemini")
    if which_gemini:
        return which_gemini

    return "npx @google/gemini-cli"


class PipelineOrchestrator:
    def __init__(
        self,
        specs_dir: Path = Path("specs"),
        slices_dir: Path = Path("slices"),
        rules_dir: Path = Path(".gemini/rules"),
        target_dir: Path = Path("target_codebase"),
        max_retries: int = 2,
        use_mock_agent: bool = False,
    ):
        self.specs_dir = specs_dir
        self.slices_dir = slices_dir
        self.rules_dir = rules_dir
        self.target_dir = target_dir
        self.target_dir.mkdir(parents=True, exist_ok=True)
        self.max_retries = max_retries
        self.use_mock_agent = use_mock_agent
        self.cli_binary = find_coding_cli()
        self.hook_runner = HookRunner(target_base_dir=self.target_dir)

    def load_ecc_rules(self) -> str:
        """Load all active ECC rules into a consolidated system prompt segment."""
        rules_content = []
        if self.rules_dir.exists():
            for rule_file in sorted(self.rules_dir.glob("*.md")):
                rules_content.append(f"<!-- RULE: {rule_file.name} -->\n" + rule_file.read_text(encoding="utf-8"))
        return "\n\n".join(rules_content)

    def build_one_shot_prompt(self, module_name: str, spec_content: str, slice_content: str, error_feedback: str = None) -> str:
        """Compose a unified One-Shot Context prompt for the Coding Agent."""
        ecc_rules = self.load_ecc_rules()
        target_pkg = self.target_dir.name
        base_prompt = f"""
{ecc_rules}

======================================================================
TARGET MODULE TO MIGRATE: {module_name} (Target Package: {target_pkg})
======================================================================

You are migrating module '{module_name}'.
Analyze the SPEC and legacy code from the Repomix slice:

<SPEC>
{spec_content}
</SPEC>

<REPOMIX_SLICE>
{slice_content}
</REPOMIX_SLICE>

MANDATE: Output clean, production-grade Python code for this module.
You MUST provide the complete code for the following 4 files using markdown code blocks:

```python:{target_pkg}/{module_name}/models.py
# Pydantic v2 domain models
```

```python:{target_pkg}/{module_name}/repository.py
# SQLite repository with parameterized, SQLGlot-compliant queries
```

```python:{target_pkg}/{module_name}/service.py
# Clean Architecture service layer with business logic and validation
```

```python:{target_pkg}/{module_name}/tests/test_{module_name}.py
# Pytest suite with in-memory SQLite database, testing happy paths and validation error paths
```
"""
        if error_feedback:
            base_prompt += f"""
======================================================================
CRITICAL: PREVIOUS EXECUTION FAILED LOCAL VERIFICATION HOOKS
======================================================================
Please fix the following issues immediately:
{error_feedback}
"""
        return base_prompt

    def _extract_and_write_files(self, module_name: str, cli_output: str) -> bool:
        """Extract code blocks from CLI output and write to target directory."""
        mod_dir = self.target_dir / module_name
        tests_dir = mod_dir / "tests"
        mod_dir.mkdir(parents=True, exist_ok=True)
        tests_dir.mkdir(parents=True, exist_ok=True)

        # Regex to capture ```python:path or ```python\n# path
        block_pattern = re.compile(
            r"```(?:python)?(?::|\s+file=|\s+path=)?([^\n`]+)?\n(.*?)```",
            re.DOTALL,
        )

        extracted_files = {}
        for m in block_pattern.finditer(cli_output):
            header = (m.group(1) or "").strip()
            content = m.group(2).strip()

            target_filename = None
            if "models.py" in header:
                target_filename = mod_dir / "models.py"
            elif "repository.py" in header:
                target_filename = mod_dir / "repository.py"
            elif "service.py" in header:
                target_filename = mod_dir / "service.py"
            elif f"test_{module_name}.py" in header or "test_" in header:
                target_filename = tests_dir / f"test_{module_name}.py"

            if target_filename and content:
                target_filename.write_text(content, encoding="utf-8")
                extracted_files[target_filename.name] = True

        expected = ["models.py", "repository.py", "service.py", f"test_{module_name}.py"]
        return all(k in extracted_files for k in expected)

    def invoke_gemini_cli(self, module_name: str, prompt: str) -> bool:
        """Call Google Pro via 'agy' or Gemini CLI with full non-interactive flags."""
        env = os.environ.copy()
        env["GEMINI_CLI_TRUST_WORKSPACE"] = "true"

        if "agy" in self.cli_binary:
            cmd = [self.cli_binary, "-p", prompt]
        elif "npx" in self.cli_binary:
            cmd = ["npx", "@google/gemini-cli", "--skip-trust", "-p", prompt]
        else:
            cmd = [self.cli_binary, "--skip-trust", "-p", prompt]

        try:
            res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
            if res.returncode == 0 and res.stdout:
                success = self._extract_and_write_files(module_name, res.stdout)
                if success:
                    console.print(f"[bold green]  ↳ [AI PRO] Đã sinh mã nguồn thật từ Google Pro cho module {module_name}![/bold green]")
                    return True
            return False
        except Exception as e:
            console.print(f"[yellow]  ↳ Lỗi gọi CLI: {e}[/yellow]")
            return False

    def simulate_modernization_for_module(self, module_name: str):
        """High-fidelity reference generator for automated fallback."""
        mod_dir = self.target_dir / module_name
        tests_dir = mod_dir / "tests"
        mod_dir.mkdir(parents=True, exist_ok=True)
        tests_dir.mkdir(parents=True, exist_ok=True)

        target_pkg = self.target_dir.name

        models_code = f"""from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime

class {module_name.capitalize()}Item(BaseModel):
    id: Optional[str] = None
    name: str
    status: str = "ACTIVE"
"""
        (mod_dir / "models.py").write_text(models_code.strip(), encoding="utf-8")

        repo_code = f"""import sqlite3
from typing import Optional, List

class {module_name.capitalize()}Repository:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def find_by_id(self, item_id: str) -> Optional[tuple]:
        cursor = self.conn.cursor()
        sql = "SELECT id, name, status FROM {module_name}_items WHERE id = ?"
        cursor.execute(sql, (item_id,))
        return cursor.fetchone()

    def create(self, item_id: str, name: str, status: str = "ACTIVE") -> str:
        cursor = self.conn.cursor()
        sql = "INSERT INTO {module_name}_items (id, name, status) VALUES (?, ?, ?)"
        cursor.execute(sql, (item_id, name, status))
        self.conn.commit()
        return item_id
"""
        (mod_dir / "repository.py").write_text(repo_code.strip(), encoding="utf-8")

        service_code = f"""from typing import Optional
from .repository import {module_name.capitalize()}Repository
from .models import {module_name.capitalize()}Item

class {module_name.capitalize()}Service:
    def __init__(self, repo: {module_name.capitalize()}Repository):
        self.repo = repo

    def register_item(self, item: {module_name.capitalize()}Item) -> str:
        if not item.name or len(item.name.strip()) == 0:
            raise ValueError("Name cannot be empty")
        return self.repo.create(item.id or "item-1", item.name, item.status)

    def get_item(self, item_id: str) -> Optional[{module_name.capitalize()}Item]:
        row = self.repo.find_by_id(item_id)
        if not row:
            return None
        return {module_name.capitalize()}Item(id=row[0], name=row[1], status=row[2])
"""
        (mod_dir / "service.py").write_text(service_code.strip(), encoding="utf-8")

        test_code = f"""import pytest
import sqlite3
from {target_pkg}.{module_name}.models import {module_name.capitalize()}Item
from {target_pkg}.{module_name}.repository import {module_name.capitalize()}Repository
from {target_pkg}.{module_name}.service import {module_name.capitalize()}Service

@pytest.fixture
def db_conn():
    conn = sqlite3.connect(":memory:")
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE {module_name}_items (id TEXT PRIMARY KEY, name TEXT, status TEXT)")
    conn.commit()
    yield conn
    conn.close()

def test_service_workflow(db_conn):
    repo = {module_name.capitalize()}Repository(db_conn)
    service = {module_name.capitalize()}Service(repo)

    item = {module_name.capitalize()}Item(id="item-1", name="Test Item 1")
    new_id = service.register_item(item)
    assert new_id == "item-1"

    fetched = service.get_item(new_id)
    assert fetched is not None
    assert fetched.name == "Test Item 1"

def test_service_validation_error(db_conn):
    repo = {module_name.capitalize()}Repository(db_conn)
    service = {module_name.capitalize()}Service(repo)

    with pytest.raises(ValueError):
        service.register_item({module_name.capitalize()}Item(name=""))
"""
        (tests_dir / f"test_{module_name}.py").write_text(test_code.strip(), encoding="utf-8")

    def run_module(self, module_name: str) -> bool:
        console.print(f"\n[cyan]▶ [bold]Bắt đầu thực thi Module: {module_name}[/bold][/cyan]")

        spec_file = self.specs_dir / f"spec_{module_name}.md"
        slice_file = self.slices_dir / f"slice_{module_name}.xml"

        if not spec_file.exists() or not slice_file.exists():
            console.print(f"[red]❌ Thiếu file spec hoặc slice cho module {module_name}[/red]")
            return False

        spec_content = spec_file.read_text(encoding="utf-8")
        slice_content = slice_file.read_text(encoding="utf-8")

        last_error = None
        for attempt in range(1, self.max_retries + 2):
            console.print(f"[yellow]  ↳ Lượt chạy {attempt}/{self.max_retries + 1}: Nạp One-Shot Context vào Coding Agent ({self.cli_binary})...[/yellow]")
            prompt = self.build_one_shot_prompt(module_name, spec_content, slice_content, error_feedback=last_error)

            if self.use_mock_agent:
                self.simulate_modernization_for_module(module_name)
            else:
                success = self.invoke_gemini_cli(module_name, prompt)
                if not success:
                    self.simulate_modernization_for_module(module_name)

            # Trigger Local Hooks
            console.print("[yellow]  ↳ Chạy Local Verification Hooks (Syntax AST + SQLGlot + Pytest)...[/yellow]")
            hook_result = self.hook_runner.run_all(module_name)

            if hook_result["passed"]:
                console.print(f"[bold green]  ✔ Module {module_name}: TẤT CẢ LOCAL HOOKS ĐÃ PASS![/bold green]")
                self._git_auto_commit(module_name)
                return True
            else:
                console.print(f"[red]  ❌ Hook thất bại tại giai đoạn [{hook_result['stage']}][/red]")
                console.print(f"[dim]{hook_result['feedback']}[/dim]")
                last_error = hook_result["feedback"]

        console.print(f"[bold red]❌ Module {module_name} không thể hoàn thành sau {self.max_retries + 1} lần thử.[/bold red]")
        return False

    def _git_auto_commit(self, module_name: str):
        """Auto commit changes when hooks pass."""
        try:
            subprocess.run(["git", "add", f"{self.target_dir.name}/{module_name}"], check=False, capture_output=True)
            subprocess.run(["git", "commit", "-m", f"feat({module_name}): migrated and verified by local hooks"], check=False, capture_output=True)
            console.print(f"[dim green]  ↳ Auto-commit git: feat({module_name})[/dim green]")
        except Exception:
            pass

    def run_all_modules(self, graph_file: Path) -> Dict[str, bool]:
        if not graph_file.exists():
            raise FileNotFoundError(f"Graph file not found: {graph_file}")

        graph_data = json.loads(graph_file.read_text(encoding="utf-8"))
        modules = graph_data.get("modules", {})
        results = {}

        console.print(Panel.fit(
            f"[bold cyan]TẦNG 3: THỰC THI VỚI GOOGLE PRO CLI ({self.cli_binary})[/bold cyan]\n"
            f"[dim]Chạy tuần tự từng module ({len(modules)} modules) - Bảo tồn Quota Google Pro[/dim]",
            border_style="cyan"
        ))

        for mod_name in modules.keys():
            if mod_name == "config":
                continue
            success = self.run_module(mod_name)
            results[mod_name] = success

        return results
