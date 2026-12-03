#!/usr/bin/env bash
# Lint and test the working tree in a throwaway container on Hades.
#
#   bash scripts/ci.sh [pytest args...]
#
# Ships every tracked and untracked-but-not-ignored file (so never local/,
# CLAUDE.md or docs/plans/) to a scratch directory under ~/grenton-ci/ on Hades,
# builds ci/Dockerfile there (cached between runs), and runs ruff check, ruff
# format --check and pytest in a container with no network. The scratch
# directory is removed on exit. Nothing touches the production Home Assistant
# container or its config. Exit code 0 means everything passed.
#
# Needs: Git Bash (git, tar, base64) and PuTTY's plink with a saved session
# "Hades" (key auth, passwordless sudo for docker on the far side).
set -euo pipefail

HOST_SESSION="${GRENTON_CI_SESSION:-Hades}"
cd "$(dirname "$0")/.."

# Files to ship: tracked plus untracked, minus gitignored, minus deleted.
files=()
while IFS= read -r -d '' f; do
    [[ -f "$f" ]] && files+=("$f")
done < <(git ls-files -z --cached --others --exclude-standard --deduplicate)

pytest_args=""
if (($#)); then
    pytest_args=$(printf '%q ' "$@")
fi

# Runs on Hades. Reads a base64 tarball of the tree on stdin.
remote=$(cat <<REMOTE
set -u
base="\$HOME/grenton-ci"
mkdir -p "\$base"
run=\$(mktemp -d "\$base/run.XXXXXX")
trap 'rm -rf "\$run"' EXIT
base64 -d | tar -xzf - -C "\$run" || { echo "ci: failed to unpack tree" >&2; exit 2; }

echo "ci: building image (cached after the first run)"
sudo docker build --quiet --tag grenton-ci:latest "\$run/ci" >/dev/null \
    || { echo "ci: image build failed" >&2; exit 2; }
sudo docker image prune --force --filter label=org.grenton.ci=1 >/dev/null

sudo docker run --rm --network none -v "\$run:/src:ro" -w /src grenton-ci:latest \
    sh -c '
        rc=0
        echo "== ruff check";          ruff check . || rc=1
        echo "== ruff format --check"; ruff format --check . || rc=1
        echo "== pytest";              python -m pytest -p no:cacheprovider tests $pytest_args || rc=1
        exit \$rc
    '
REMOTE
)

echo "ci: shipping ${#files[@]} files to $HOST_SESSION"
set +e
printf '%s\0' "${files[@]}" \
    | tar -czf - --null -T - \
    | base64 \
    | plink -load "$HOST_SESSION" -batch "$remote"
rc=$?
set -e

if ((rc == 0)); then
    echo "ci: PASS"
else
    echo "ci: FAIL (exit $rc)" >&2
fi
exit "$rc"
