#!/bin/sh
set -eu

# The fake Codex CLI in tests/bin needs jq.
command -v jq >/dev/null || { echo 'tests need jq' >&2; exit 1; }
project_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
python3 "$project_root/tests/test_proxy.py" "$@"
