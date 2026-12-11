#!/usr/bin/env bash
# Gas City check: after the QA agent sets up a test framework, re-profile and
# require a test command that runs and passes. Exit: 0 pass, 1 fail, 75 infra.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for d in "$HERE/../../../scripts/factory" "${GC_CITY_PATH:-}/scripts/factory" "${GC_PACK_DIR:-}/scripts/factory"; do
  if [ -f "$d/profiler.py" ]; then
    WD="$(python3 -c "import sys; sys.path.insert(0, '$d'); from common import resolve_workdir; print(resolve_workdir(None))")" || exit 75
    exec python3 "$d/profiler.py" --workdir "$WD" --refresh-tests --test-runs 1
  fi
done
echo "factory-bootstrap: cannot find scripts/factory" >&2
exit 75
