"""
Hook: Run Unit Tests with Pytest
Executes pytest against the modernized module test suite.
"""

from pathlib import Path
import subprocess
import sys
from typing import Dict, Any


def run_module_tests(tests_dir: Path) -> Dict[str, Any]:
    if not tests_dir.exists():
        return {
            "status": "FAIL",
            "errors": [f"Tests directory not found: {tests_dir}"],
            "stdout": "",
        }

    cmd = [sys.executable, "-m", "pytest", "-v", str(tests_dir)]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=45,
        )
        if proc.returncode == 0:
            return {"status": "PASS", "errors": [], "stdout": proc.stdout}
        else:
            return {
                "status": "FAIL",
                "errors": [f"Pytest failed with exit code {proc.returncode}"],
                "stdout": proc.stdout + "\n" + proc.stderr,
            }
    except Exception as e:
        return {"status": "FAIL", "errors": [str(e)], "stdout": ""}


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("tests")
    res = run_module_tests(target)
    print(res["stdout"])
    if res["status"] == "FAIL":
        sys.exit(1)
    sys.exit(0)
