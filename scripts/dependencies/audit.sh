#!/bin/bash
# Checks the locked Python packages of every image against the public vulnerability databases. Fails when it finds
# something that isn't in accepted.txt. Runs in a throwaway container of the dev image. It sends package names and
# versions, nothing else.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
export MSYS_NO_PATHCONV=1
here=$(pwd -W 2>/dev/null || pwd)
docker run --rm --memory 1g --entrypoint bash -e HOME=/tmp -w /p \
    -v "$here/pyproject.toml:/p/pyproject.toml:ro" -v "$here/uv.lock:/p/uv.lock:ro" \
    -v "$here/scripts/dependencies/accepted.txt:/p/accepted.txt:ro" benefits-lakehouse/dev:local -c '
    set -uo pipefail
    accepted=(); failed=0
    while read -r number day why; do
        [[ $number == "" || $number == \#* ]] && continue
        # A word in the place of the day would be "later" than any day, so accepted for ever.
        [[ $day == 20[0-9][0-9]-[01][0-9]-[0-3][0-9] ]] || { echo "accepted.txt: $number has no day"; exit 1; }
        if [[ $(date +%F) < $day ]]; then accepted+=(--ignore-vuln "$number"); else echo "Look again at $number: $why"; fi
    done < accepted.txt
    # The lock file has other versions for other Pythons, so ask with the one that is in the image.
    for group in spark:3.10 tools:3.12 dbt:3.12 dev:3.10; do
        name=${group%:*}; python=${group#*:}
        echo "=== $name, Python $python"
        uv export --frozen --no-emit-project --only-group "$name" --no-hashes -o "/tmp/$name.txt" -q &&
        uv tool run --quiet --python "$python" pip-audit --requirement "/tmp/$name.txt" "${accepted[@]}" \
            --no-deps --disable-pip --progress-spinner off 2>&1 | grep -v "^WARNING:pip_audit._cli" || failed=1
    done
    exit $failed'
