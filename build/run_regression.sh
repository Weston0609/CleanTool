#!/usr/bin/env bash
# CleanTool regression runner (source workspace). Read-only except build/ temp dirs.
# Usage: bash build/run_regression.sh [--quick]
# Exit code 0 only when every stage passes.
set -u
cd "$(dirname "$0")/.." || exit 2
QUICK=0
[ "${1:-}" = "--quick" ] && QUICK=1
FAIL=0
declare -a NAMES=() RESULTS=()

run_stage() {
  local name="$1"; shift
  echo "==== $name"
  if "$@"; then
    NAMES+=("$name"); RESULTS+=("PASS")
  else
    local rc=$?
    if [ "$rc" -eq 3 ]; then
      NAMES+=("$name"); RESULTS+=("SKIP")
    else
      FAIL=1
      NAMES+=("$name"); RESULTS+=("FAIL")
    fi
  fi
}

run_stage "unit-tests" python -m unittest discover -s tests

if [ "$QUICK" -eq 0 ]; then
  run_stage "gui-smoke" env PYTHONPATH=. python build/gui_smoke_160.py
  run_stage "p321-yellow-e2e" bash build/p321_e2e_160.sh
  run_stage "p322-npm-pip-e2e" bash build/p322_e2e_155.sh
fi

echo
echo "==== summary"
for i in "${!NAMES[@]}"; do
  printf '  %-22s %s\n' "${NAMES[$i]}" "${RESULTS[$i]}"
done
if [ "$FAIL" -ne 0 ]; then
  echo "REGRESSION=FAIL"
  exit 1
fi
echo "REGRESSION=PASS"
