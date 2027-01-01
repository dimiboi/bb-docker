#!/bin/sh
# Check the built controller image against a real Docker daemon: the pinned
# GitHub CLI, the unprivileged login writer and a corrupt archive. Uses a
# synthetic login and needs network access for the archive check.
# Usage: sh tests/controller-image.sh IMAGE, from the repository root.
set -eu

image=${1:?usage: sh tests/controller-image.sh IMAGE}
version=$(sed -n 's/^version=//p' controller/install-gh.sh)

fail() {
    echo "controller image check failed: $*" >&2
    exit 1
}

# The default user is node, as in production.
docker run --rm --entrypoint sh -v "$PWD/controller:/mnt:ro" "$image" -eu -c '
    test "$(id -un)" = node
    test "$(gh --version | sed -n 1p | cut -d" " -f3)" = "'"$version"'" || { echo "gh version differs from the pin" >&2; exit 1; }
    test "$(command -v gh)" = /usr/local/bin/gh

    # First write creates a private directory and file. A repeat replaces the file.
    login="gho_synthetic-image-check-aaaaaaaaaaaaaaaaaaaa"
    printf "github.com:\n    oauth_token: %s\n" "$login" | write-gh-hosts
    hosts=$HOME/.config/gh/hosts.yml
    test "$(stat -c %a "$HOME/.config/gh")" = 700
    test "$(stat -c %a "$hosts")" = 600
    first=$(stat -c %i "$hosts")
    printf "github.com:\n    oauth_token: %s\n" "$login" | write-gh-hosts
    test "$(stat -c %i "$hosts")" != "$first"
    test "$(ls -A "$HOME/.config/gh")" = hosts.yml

    # The controller gh reads the copied file and nothing calls GitHub.
    test "$(gh auth token --hostname github.com)" = "$login"

    # A corrupt archive fails and installs nothing.
    sed -E "s/sha256=[0-9a-f]{64}/sha256=$(printf "%064d" 0)/" /mnt/install-gh.sh >/tmp/corrupt.sh
    mkdir /tmp/target
    if sh /tmp/corrupt.sh /tmp/target; then echo "a corrupt archive was installed" >&2; exit 1; fi
    test -z "$(ls -A /tmp/target)"
' || fail "see the output above"
echo "controller image check passed: gh $version"
