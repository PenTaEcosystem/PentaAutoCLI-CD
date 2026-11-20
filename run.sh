#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

PYTHON="${PYTHON:-python3}"
if [ -x "$ROOT_DIR/.venv/bin/python" ]; then
  PYTHON="$ROOT_DIR/.venv/bin/python"
fi

MODE="${1:-web}"
case "$MODE" in
  web|ui|server)
    HOST="${HOST:-0.0.0.0}"
    PORT="${PORT:-8080}"
    exec "$PYTHON" -m uvicorn web.server:app --host "$HOST" --port "$PORT"
    ;;
  split)
    shift || true
    exec "$PYTHON" cli.py split "${@:-}"
    ;;
  test|pytest)
    exec "$PYTHON" -m pytest engine/tests --basetemp .pytest_tmp_verify -v
    ;;
  gate|verify)
    "$PYTHON" engine/hooks/pre_ci_gate.py gates/fixtures/clean_production_output
    ! "$PYTHON" engine/hooks/pre_ci_gate.py gates/fixtures/bad_ai_output
    ;;
  *)
    exec "$PYTHON" cli.py "$MODE" "${@:2}"
    ;;
esac
