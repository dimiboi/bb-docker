#!/bin/bash
# Used in place of worker/build.sh in the disposable migration checkout.
set -euo pipefail
context=$(mktemp -d)
trap 'rm -rf "$context"' EXIT
cp worker/codex_guard.py security/codex-policy/requirements.toml vm/fixtures/migration-start.sh "$context/"
docker build --tag "$1" -f vm/fixtures/migration.Dockerfile "$context"
