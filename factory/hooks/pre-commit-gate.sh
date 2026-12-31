#!/usr/bin/env bash
# Deterministic Plugin/Hook Gate (Pre-Commit / Pre-Merge Harness Hook)
# - On `explore/*` branches: runs 0.0x Harness Tax `explore check` for staged `explore/<id>/` files,
#   while strictly blocking mixed production/L3 edits on exploration branches.
# - On all other branches: runs the 5-stage Dark Factory Harness with human-readable `--format pretty`
#   (override with FACTORY_HOOK_FORMAT=json if machine output is needed).
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="$ROOT_DIR/.venv/bin/python3"
if [[ ! -x "$PY" ]]; then
  PY="python3"
fi

ACTOR="${FACTORY_ACTOR:-agent}"
FORMAT="${FACTORY_HOOK_FORMAT:-pretty}"
BRANCH="$(git -C "$ROOT_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")"
CHANGED="$(git -C "$ROOT_DIR" diff --cached --name-only || true)"

# Layer 0 Exploration Branch Path: allow committing disposable spikes on `explore/*` branches
# while blocking any leak outside `explore/` (main merge remains strictly blocked by CI & main hook).
if [[ "$BRANCH" == explore/* ]] && [[ -n "$CHANGED" ]]; then
  NON_EXPLORE=""
  FIRST_EXP_ID=""
  while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    if [[ "$f" != explore/* ]]; then
      NON_EXPLORE+="$f "
    elif [[ -z "$FIRST_EXP_ID" ]]; then
      rest="${f#explore/}"
      FIRST_EXP_ID="${rest%%/*}"
    fi
  done <<< "$CHANGED"

  if [[ -n "$NON_EXPLORE" ]]; then
    echo "[pre-commit] BLOCKED on exploration branch '$BRANCH': cannot mix non-explore files ($NON_EXPLORE)." >&2
    echo "  -> Keep exploration commits strictly under explore/<exp-id>/, or switch to a feature branch." >&2
    exit 1
  fi

  EXP_ID="${BRANCH#explore/}"
  if [[ ! -d "$ROOT_DIR/explore/$EXP_ID" ]] && [[ -n "$FIRST_EXP_ID" ]]; then
    EXP_ID="$FIRST_EXP_ID"
  fi
  # shellcheck disable=SC2086
  exec "$PY" "$ROOT_DIR/factory/cli.py" explore check "$EXP_ID" --changed $CHANGED
fi

set +e
if [[ -n "$CHANGED" ]]; then
  # shellcheck disable=SC2086
  "$PY" "$ROOT_DIR/factory/runner/factory_runner.py" --format "$FORMAT" --actor "$ACTOR" --changed $CHANGED
  RC=$?
else
  "$PY" "$ROOT_DIR/factory/runner/factory_runner.py" --format "$FORMAT" --actor "$ACTOR"
  RC=$?
fi
set -e

if [[ $RC -ne 0 ]] && [[ "$ACTOR" == "agent" ]]; then
  echo "" >&2
  echo "[pre-commit] Tip: If you are a Platform Operator intentionally updating L3 harness files, run:" >&2
  echo "  FACTORY_ACTOR=operator git commit ..." >&2
fi
exit $RC
