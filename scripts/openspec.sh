#!/bin/bash
# Install the pinned OpenSpec CLI and its global skills for Claude Code, Codex and Pi. Runs as box in the worker.
set -euo pipefail
version=2.3.0
export PATH="$HOME/.npm-global/bin:$PATH" OPENSPEC_TELEMETRY=0
npm install -g --no-fund --no-audit --loglevel=error "@fission-ai/openspec@$version"
test "$(openspec --version)" = "$version"
# Sandboxed commands cannot reach the telemetry endpoint.
openspec config set telemetry.enabled false
openspec config set profile custom
openspec config set workflows '["propose","explore","new","continue","apply","update","sync","archive","verify"]'

# Global init also scaffolds and registers a project in the working directory. Use a throwaway one.
registry="$HOME/.local/share/openspec/projects.json"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
if [ -e "$registry" ]; then cp -p "$registry" "$scratch/projects.json"; fi
mkdir "$scratch/init"
(cd "$scratch/init" && openspec init --scope global --tools claude,codex,pi --no-animation >/dev/null)
if [ -e "$scratch/projects.json" ]; then cp -p "$scratch/projects.json" "$registry"; else rm -f "$registry"; fi

for skill in openspec openspec-{propose,explore,new-change,continue-change,apply-change,update-change,sync-specs,archive-change,verify-change}; do
    test -f "$HOME/.agents/skills/$skill/SKILL.md" && test -f "$HOME/.claude/skills/$skill/SKILL.md"
done
echo "OpenSpec $version with 10 global skills in ~/.agents/skills and ~/.claude/skills"
