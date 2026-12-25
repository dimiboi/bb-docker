#!/bin/sh
set -eu
python3 -I /etc/codex/guard.py prepare
exec /usr/local/sbin/bb-box-start.upstream "$@"
