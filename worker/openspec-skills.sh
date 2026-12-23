#!/bin/bash
set -euo pipefail

source_dir=$(dirname "$(realpath "$0")")
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
install -d /opt/openspec "$scratch/home" "$scratch/project" /usr/local/share/openspec
cp "$source_dir"/package{,-lock}.json /opt/openspec/
export npm_config_cache="$scratch/npm"
(cd /opt/openspec && npm ci --ignore-scripts --no-fund --no-audit)
cat >/usr/local/bin/openspec <<'LAUNCHER'
#!/bin/sh
export OPENSPEC_TELEMETRY=0
exec /opt/openspec/node_modules/.bin/openspec "$@"
LAUNCHER
chmod 0755 /usr/local/bin/openspec

# Generate the ten skill trees in a throwaway home and project at build time.
export HOME="$scratch/home" OPENSPEC_TELEMETRY=0
cd "$scratch/project"
test "$(openspec --version)" = 2.3.0
openspec config set telemetry.enabled false
openspec config set profile custom
openspec config set workflows '["propose","explore","new","continue","apply","update","sync","archive","verify"]'
openspec init --scope global --tools codex --no-animation
for skill in openspec openspec-{propose,explore,new-change,continue-change,apply-change,update-change,sync-specs,archive-change,verify-change}; do
    test -s "$HOME/.agents/skills/$skill/SKILL.md"
done
cp -R "$HOME/.agents/skills" /usr/local/share/openspec/
