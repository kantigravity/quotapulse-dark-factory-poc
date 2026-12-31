#!/usr/bin/env bash
# Deterministic Plugin/Hook Gate (Pre-Commit / Pre-Merge Harness Hook)
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="$ROOT_DIR/.venv/bin/python3"
if [[ ! -x "$PY" ]]; then
  PY="python3"
fi
ACTOR="${FACTORY_ACTOR:-agent}"
CHANGED=$(git -C "$ROOT_DIR" diff --cached --name-only || true)
if [[ -n "$CHANGED" ]]; then
  # shellcheck disable=SC2086
  exec "$PY" "$ROOT_DIR/factory/runner/factory_runner.py" --actor "$ACTOR" --changed $CHANGED
else
  exec "$PY" "$ROOT_DIR/factory/runner/factory_runner.py" --actor "$ACTOR"
fi
