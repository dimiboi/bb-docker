#!/bin/bash
# Rewrite Ubuntu apt sources to HTTPS in build images; fail on unhandled HTTP.
set -euo pipefail
root=${APT_HTTPS_ROOT:-}
for file in "$root/etc/apt/sources.list" "$root"/etc/apt/sources.list.d/*.sources; do
    [[ -f $file ]] || continue
    sed \
        -e 's#http://archive.ubuntu.com/ubuntu/#https://archive.ubuntu.com/ubuntu/#g' \
        -e 's#http://security.ubuntu.com/ubuntu/#https://security.ubuntu.com/ubuntu/#g' \
        -e 's#http://ports.ubuntu.com/ubuntu-ports/#https://ports.ubuntu.com/ubuntu-ports/#g' \
        "$file" >"$file.apt-https.tmp"
    mv "$file.apt-https.tmp" "$file"
    if awk '!/^[[:space:]]*#/ && /http:\/\// {found=1} END {exit !found}' "$file"; then
        echo "apt: unsupported HTTP source in $file" >&2
        exit 1
    fi
done
