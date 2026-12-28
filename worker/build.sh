#!/bin/bash
# Run from the release root on the Linux Docker host.
set -euo pipefail

if [[ $# != 1 || -z ${1:-} || $1 == -* ]]; then
    echo "Usage: bash worker/build.sh TAG" >&2
    exit 2
fi
tag=$1
box_revision=6f4e3ff86e853e7d385956ea6c1a3bce7885d413
box_sha256=413ca01ab11441531a4aa094c67eee18e61515ab90017407ffe9e6888a9733be

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
context=$scratch/context
mkdir -p "$context/worker"
curl --fail --silent --show-error --location --retry 3 \
    "https://codeload.github.com/ahkohd/bb-box/tar.gz/$box_revision" -o "$scratch/bb-box.tar.gz"
actual=$(sha256sum "$scratch/bb-box.tar.gz")
if [[ ${actual%% *} != "$box_sha256" ]]; then
    echo "BB Box source archive did not match the pinned SHA-256" >&2
    exit 1
fi

# Keep upstream's context layout and add only the release inputs named here.
setup=bb-box-$box_revision/setup
tar -xzf "$scratch/bb-box.tar.gz" -C "$context" --strip-components=2 \
    "$setup/docker/Dockerfile" "$setup/docker/customize.sh" "$setup/docker/start" "$setup/docker/fork-hold" \
    "$setup/proxmox-lxc/host/common.sh" "$setup/proxmox-lxc/template"
cp worker/{package.json,package-lock.json,openspec-skills.sh,chrome.sh,fnm-node.sh,apt-https.sh,link-tools.sh,start} "$context/worker/"
cp worker/codex_guard.py "$context/worker/"
cp security/codex-policy/requirements.toml "$context/worker/codex-requirements.toml"
cp security/claude-policy/{managed-settings,candidate}.json "$context/worker/"
cp security/bb-cli/claude-bb engine/docker "$context/worker/"
cat worker/chrome-packages.txt >>"$context/proxmox-lxc/template/baseline-packages.txt"

python3 -I worker/prepare_build.py "$context/docker/Dockerfile" "$context/proxmox-lxc/template"

# One build lets BuildKit use the upstream linux stage directly and avoids a
# shared mutable base tag. Give the worker its own tag for BB Box to select.
{
    cat "$context/docker/Dockerfile"
    printf '\n'
    cat worker/Dockerfile
} >"$context/Dockerfile"
DOCKER_BUILDKIT=1 docker build --target worker --tag "$tag" \
    --build-arg "BB_BOX_REVISION=$box_revision" --build-arg "IMAGE_SOURCES_SHA256=$box_sha256" "$context"
