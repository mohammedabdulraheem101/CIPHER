#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

PYTHON_BIN="${PYTHON_BIN:-$PROJECT_DIR/.venv/bin/python}"

if [[ ! -x "$PYTHON_BIN" ]]; then
  if command -v python3 >/dev/null 2>&1 && [[ -x "$(command -v python3)" ]]; then
    PYTHON_BIN="$(command -v python3)"
  else
    echo "CIPHER backend cannot start: no executable Python 3.10+ was found." >&2
    echo "Create a fresh environment with: python3.11 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt" >&2
    exit 1
  fi
fi

PYTHON_VERSION="$($PYTHON_BIN -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
if [[ -z "$PYTHON_VERSION" ]]; then
  echo "CIPHER backend cannot start: $PYTHON_BIN is not a working Python interpreter." >&2
  echo "The current .venv may point to an uninstalled system Python. Recreate it with Python 3.10+." >&2
  exit 1
fi

exec "$PYTHON_BIN" -m uvicorn backend.main:app --reload --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"
