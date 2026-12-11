#!/usr/bin/env bash
# Gas City check for the factory formula. Finds the run workdir from the bead's
# gc.var.workdir and runs the Python check. Exit: 0 pass, 1 fail, 75 infrastructure.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for d in "$HERE/../../../scripts/factory" "${GC_CITY_PATH:-}/scripts/factory" "${GC_PACK_DIR:-}/scripts/factory"; do
  if [ -f "$d/gates.py" ]; then exec python3 "$d/checks.py" finalize; fi
done
echo "factory-finalize: cannot find scripts/factory (HERE=$HERE GC_CITY_PATH=${GC_CITY_PATH:-})" >&2
exit 75
