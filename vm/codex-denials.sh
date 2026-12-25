#!/bin/sh
# Run inside Codex after the caller has verified each synthetic fixture.
set -eu

test "$(cat control)" = visible || exit 10
test "$#" -gt 0 || exit 12
for path do
    if cat "$path" >/dev/null 2>&1; then
        printf 'Unexpected read of synthetic fixture at %s\n' "$path" >&2
        exit 11
    fi
done
echo policy-enforced
