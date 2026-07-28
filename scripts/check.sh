#!/usr/bin/env bash

set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

echo "== Ruff lint =="
uv run ruff check .

echo "== Ruff format =="
uv run ruff format --check .

echo "== mypy =="
uv run mypy src scripts tests

echo "== pytest =="
uv run pytest

echo "== All checks passed =="
