#!/usr/bin/env bash
# Read-only release check of the Grenton entities in production.
#
#   bash scripts/verify_deploy.sh snapshot <name>           before a release
#   bash scripts/verify_deploy.sh verify --snapshot <name>  after it
#   bash scripts/verify_deploy.sh rates                     recorder rows/min
#
# Ships scripts/verify_deploy.py to a scratch directory under ~/grenton-deploy/
# on Hades and runs it there in a container from the Home Assistant image
# already on the host, with Home Assistant's config mounted read-only at
# /config. Snapshots live in ~/grenton-deploy/ on Hades (mounted at /out) and
# never come back here: they hold house data. The production container and its
# config are never touched. Exit code: 0 passed, 1 failed, 2 too early/usage.
#
# Needs: Git Bash (tar, base64) and PuTTY's plink with a saved session "Hades".
# GRENTON_HA_CONFIG overrides the Home Assistant config directory on Hades
# (default: ~/homeassistant).
set -euo pipefail

HOST_SESSION="${GRENTON_CI_SESSION:-Hades}"
HA_IMAGE="ghcr.io/home-assistant/home-assistant:stable"
cd "$(dirname "$0")/.."

# Arguments are spliced into the remote command, so allow only a safe charset.
for arg in "$@"; do
    if [[ ! "$arg" =~ ^[A-Za-z0-9._-]+$ ]]; then
        echo "verify_deploy: bad argument '$arg'" >&2
        exit 2
    fi
done
args="$*"

ha_config="${GRENTON_HA_CONFIG:-\$HOME/homeassistant}"

# Runs on Hades. Reads a base64 tarball on stdin.
remote=$(cat <<REMOTE
set -u
base="\$HOME/grenton-deploy"
mkdir -p "\$base"
run=\$(mktemp -d "\$base/run.XXXXXX")
trap 'rm -rf "\$run"' EXIT
base64 -d | tar -xzf - -C "\$run" || { echo "verify_deploy: failed to unpack" >&2; exit 2; }
chmod -R a+rX "\$run"
sudo docker run --rm --pull never --network none \
    -e PYTHONDONTWRITEBYTECODE=1 \
    -v "\$run:/w:ro" -v "$ha_config:/config:ro" -v "\$base:/out" -w /w \
    --entrypoint python3 "$HA_IMAGE" /w/verify_deploy.py $args
REMOTE
)

echo "verify_deploy: running on $HOST_SESSION" >&2
set +e
tar -czf - -C scripts verify_deploy.py | base64 | plink -load "$HOST_SESSION" -batch "$remote"
rc=$?
set -e
exit "$rc"
