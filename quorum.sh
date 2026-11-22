#!/usr/bin/env bash
# quorum.sh — compatibility wrapper for the Python-backed round-1 runner.
# Usage: quorum.sh [--models label,label] [--profile audit|panel] <question_file> [output_dir]

set -u

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$SCRIPT_DIR/quorum.py" run "$@"
