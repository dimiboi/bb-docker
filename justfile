default:
    @just --list

# Check scripts, policies, Compose and deployment behavior without a server.
test:
    python3 -m unittest discover -s tests -v

# Check shell scripts with ShellCheck.
lint:
    shellcheck -S warning entrypoint.sh security/recover.sh security/loader/entrypoint.sh engine/certs.sh engine/engine/runc engine/engine/start engine/loader/entrypoint.sh

# Preview the committed revision on the configured host.
plan:
    python3 scripts/deploy.py plan

# Deploy HEAD from a clean checkout over SSH.
deploy:
    python3 scripts/deploy.py deploy

# Show the current release and service status.
status:
    python3 scripts/deploy.py status

# Reapply the previous release. Persistent data is not reverted.
rollback:
    python3 scripts/deploy.py rollback
