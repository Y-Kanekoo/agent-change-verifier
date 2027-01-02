#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export UV_CACHE_DIR="$PWD/.uv-cache"
export UV_PYTHON_INSTALL_DIR="$PWD/.uv-python"
export TMPDIR="$PWD/.tmp"
# pytest の tmp_path（.tmp 配下）から親リポジトリの .git を誤って辿らないようにする。
export GIT_CEILING_DIRECTORIES="$TMPDIR"
mkdir -p "$TMPDIR"
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy --strict src
uv run --locked mypy --strict --platform win32 src
uv run --locked mypy --strict scripts/measure_precision.py scripts/check_package.py
uv run --locked python scripts/scan_secrets.py .
uv run --locked pytest
