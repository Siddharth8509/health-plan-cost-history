#!/bin/bash
# Formatting, linting, type checks and unit tests. Runs inside the dev container.
# The parts don't depend on each other, so they run at the same time.
set -uo pipefail
cd /app
out=$(mktemp -d)
parts=()
declare -A pid
start() {  # name, command...
    local name=$1; shift
    "$@" >"$out/$name" 2>&1 &
    pid[$name]=$!
    parts+=("$name")
}
start lint bash -c "ruff format --check . && ruff check ."
start types ty check src tools
start dashboards python3 -m tools.dashboards --check
start dbt-rules python3 -m tools.check_dbt_rules
start dictionary python3 -m tools.data_dictionary --check
start unit python3 -m pytest -p no:cacheprovider -m "not integration and not spark"
# Four Spark sessions share the slower tests. With a fifth one the 4 GB of this container are full, and all get slower.
start spark python3 -m pytest -p no:cacheprovider -m "spark and not integration" -n 4 --dist loadfile
status=0
# Whether the tests ran at all: without a number of passed tests, "no error" means nothing.
counted() { [[ $1 != unit && $1 != spark ]] || grep -q '[0-9] passed' "$out/$1"; }
for name in "${parts[@]}"; do
    if wait "${pid[$name]}" && counted "$name"; then echo "PASS  $name $(tail -n 1 "$out/$name")"; else echo "FAIL  $name"; cat "$out/$name"; status=1; fi
done
exit $status
