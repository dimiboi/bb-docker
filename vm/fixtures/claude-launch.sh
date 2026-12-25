#!/bin/bash
# Project override in the disposable VM. Use the actual image launcher and SDK.
set -euo pipefail
export ANTHROPIC_BASE_URL=http://127.0.0.1:39761
export ANTHROPIC_API_KEY=synthetic
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
exec /usr/local/bin/claude-bb "$@"
