#!/usr/bin/env bash
# Copy this tree to an Android device running Termux, and restart the catalogue there if
# it is running.
#
#   deploy/android/push.sh note10
#
# The device's ~/libnodes becomes this tree, less what a device has no use for. Its
# .venv/ is its own (deploy/android/README.md builds it) and its state is outside the
# tree, so --delete can take neither.
set -euo pipefail

host="${1:?usage: push.sh <ssh host>}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

rsync -az --delete \
    --exclude '.venv/' \
    --exclude 'var/' \
    --exclude '.git/' \
    --exclude '.claude/' \
    --exclude '__pycache__/' \
    --exclude '.pytest_cache/' \
    --exclude '.ruff_cache/' \
    --exclude 'design_handoff_libnodes/' \
    --exclude 'shots/' \
    --exclude 'tests/' \
    "$here/" "$host:libnodes/"

# One remote word, already quoted: ssh re-splits anything else.
ssh -o BatchMode=yes "$host" \
    'if libnodes status > /dev/null 2>&1; then libnodes restart; else echo "copied; LibNodes is not running there"; fi'
