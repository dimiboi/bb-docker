#!/bin/sh
# Install only from the verified upstream archive and its committed lockfile.
set -eu

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
cd /opt/bb-box
python3 -I /tmp/box_pin.py /etc/bb-box/source.json "$scratch/bb-box.tar.gz"
tar -xzf "$scratch/bb-box.tar.gz" --strip-components=1 --no-same-owner
npm ci --ignore-scripts --omit=dev --omit=optional --no-audit --no-fund
mkdir -p dist
chmod -R go-w /opt/bb-box
