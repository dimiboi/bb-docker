#!/bin/bash
set -euo pipefail

version=159.0.8154.112
case "$1" in
    amd64)
        platform=linux64
        sha256=6b10f4a9d82f26bff4c2ad4884f3ff955245de7cd8c9ec0745eee485fdd2f4eb
        ;;
    arm64)
        platform=linux-arm64
        sha256=e843c235a8544e90d5db31d8113d49b3cffc40e57e3701280791a455c2994b5d
        ;;
    *)
        echo "Unsupported Chrome architecture: $1" >&2
        exit 1
        ;;
esac
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
curl --fail --silent --show-error --location --retry 3 \
    "https://storage.googleapis.com/chrome-for-testing-public/$version/$platform/chrome-$platform.zip" \
    -o "$scratch/chrome.zip"
printf '%s  %s\n' "$sha256" "$scratch/chrome.zip" | sha256sum --check --status
unzip -q "$scratch/chrome.zip" -d "$scratch"
mv "$scratch/chrome-$platform" /opt/chrome
# Use Chromium's unprivileged user namespace sandbox under the BB Box profile.
chmod 0755 /opt/chrome/chrome_sandbox
ln -s /opt/chrome/chrome /usr/local/bin/chromium
test "$(/usr/local/bin/chromium --version | sed 's/ *$//')" = "Google Chrome for Testing $version"
