#!/usr/bin/env bash
# Read-only smoke check of the protocol layer against the real CLU.
#
#   bash scripts/live.sh
#
# Ships the protocol modules (protocol.py, client.py, tftp.py, objects.py) as a
# throwaway `grenton` package, plus scripts/live_smoke.py, to a scratch
# directory under ~/grenton-live/ on Hades, and runs the script there in a
# container from the Home Assistant image already on the host, on the host
# network (so CLU pushes come back), with Home Assistant's .storage mounted
# read-only for the CLU address and key. The scratch directory is removed on
# exit. The production container and its config are never touched, and the
# script never calls set() or execute(). It prints counts only.
#
# Needs: Git Bash (tar, base64) and PuTTY's plink with a saved session "Hades".
# GRENTON_HA_CONFIG overrides the Home Assistant config directory on Hades
# (default: ~/homeassistant).
set -euo pipefail

HOST_SESSION="${GRENTON_CI_SESSION:-Hades}"
HA_IMAGE="ghcr.io/home-assistant/home-assistant:stable"
cd "$(dirname "$0")/.."

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
mkdir "$stage/grenton"
: >"$stage/grenton/__init__.py"
for module in protocol client tftp objects; do
    cp "custom_components/grenton/$module.py" "$stage/grenton/"
done
cp scripts/live_smoke.py "$stage/"

ha_config="${GRENTON_HA_CONFIG:-\$HOME/homeassistant}"

# Runs on Hades. Reads a base64 tarball on stdin.
remote=$(cat <<REMOTE
set -u
base="\$HOME/grenton-live"
mkdir -p "\$base"
run=\$(mktemp -d "\$base/run.XXXXXX")
trap 'rm -rf "\$run"' EXIT
base64 -d | tar -xzf - -C "\$run" || { echo "live: failed to unpack" >&2; exit 2; }
chmod -R a+rX "\$run"
sudo docker run --rm --pull never --network host \
    -e PYTHONDONTWRITEBYTECODE=1 \
    -v "\$run:/w:ro" -v "$ha_config/.storage:/storage:ro" -w /w \
    --entrypoint python3 "$HA_IMAGE" /w/live_smoke.py
REMOTE
)

echo "live: running the smoke check on $HOST_SESSION"
set +e
tar -czf - -C "$stage" . | base64 | plink -load "$HOST_SESSION" -batch "$remote"
rc=$?
set -e
exit "$rc"
