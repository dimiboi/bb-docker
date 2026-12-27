default:
    @just --list

# Check scripts, policies, Compose and deployment behavior without a server.
test:
    python3 -m unittest discover -s tests -v

# Check shell scripts with ShellCheck.
lint:
    shellcheck -S warning docs/engine-test/run.sh tests/fixtures/*.sh vm/*.sh vm/fixtures/*.sh worker/*.sh worker/start entrypoint.sh security/recover.sh security/loader/entrypoint.sh engine/certs.sh engine/engine/runc engine/engine/start engine/loader/entrypoint.sh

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

# Restore the current verified release after a failed deployment.
recover:
    python3 scripts/deploy.py recover

# Back up and move an existing worker home before its first rebuild.
migrate-worker:
    python3 scripts/deploy.py migrate-worker

# Create and verify a full-state backup on the host.
backup reason="manual":
    python3 scripts/deploy.py backup "{{reason}}"

# Create a backup including compressed service image archives.
backup-images reason="manual":
    python3 scripts/deploy.py backup "{{reason}}" --images

# Restore a verified backup by its exact ID. Discards later changes.
restore backup_id:
    python3 scripts/deploy.py restore "{{backup_id}}"

# Run the production worker image upgrade and recovery suite in a disposable guest.
e2e-full:
    python3 -m vm.run e2e-full

# Start or resume the private Debian test guest.
vm-up:
    python3 -m vm.run up

# Deploy committed HEAD to the test guest only.
vm-deploy:
    python3 -m vm.run deploy

# Deploy HEAD and check BB Box and the development engine in the test guest.
vm-test:
    python3 -m vm.run test

# Open an interactive shell in the test guest.
vm-ssh:
    python3 -m vm.run ssh

# Stop the test guest and retain its state.
vm-down:
    python3 -m vm.run down

# Delete the persistent test guest and its data.
vm-destroy:
    python3 -m vm.run destroy

# Run the full deployment and recovery suite in a disposable guest.
e2e:
    python3 -m vm.run e2e
