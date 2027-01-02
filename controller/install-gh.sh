#!/bin/sh
# Install the GitHub CLI release that the pinned BB Box worker image also uses.
# Usage: install-gh.sh [bin-directory]
set -eu

version=2.106.1
case "$(dpkg --print-architecture)" in
    amd64) arch=amd64; sha256=1bbab1a7006c882dcfb729ea48dd592958b0a681b38da26692018f941955266d ;;
    arm64) arch=arm64; sha256=b661012cb007e5bb27ddc95946c1a4280d266f93af0c99cae7623b7480b72024 ;;
    *) echo "Unsupported GitHub CLI architecture: $(dpkg --print-architecture)" >&2; exit 1 ;;
esac

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
archive="$scratch/gh.tar.gz"
curl --fail --silent --show-error --location --retry 3 \
    "https://github.com/cli/cli/releases/download/v$version/gh_${version}_linux_$arch.tar.gz" \
    -o "$archive"
printf '%s  %s\n' "$sha256" "$archive" | sha256sum --check --status
tar -xzf "$archive" -C "$scratch" --strip-components=1 --no-same-owner
install -m 0755 "$scratch/bin/gh" "${1:-/usr/local/bin}/gh"
