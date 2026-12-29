# Proposal

## Why

The deployer rejects every installed BB version change, and the candidate settings helper expects the new version while the old controller is still running. We need to upgrade BB 0.52.0 to 0.52.1 from a reviewed commit without preparing the host by hand or risking a downgrade after BB starts migrating data.

## What Changes

- Allow a reviewed forward step on an existing verified release. Preview the old and new versions, reject drift and downgrades, and keep fresh setup and adoption separate.
- Pin `bb-app` 0.52.1 and replace only the controller on an otherwise matching installation. Reuse the data bind, installed BB Box, worker, home, development engine and TLS.
- Use the existing deployment journal to retry the same upgrade against the original thread and file observations. Once the new controller may have started, prevent recovery from launching the old version.
- Keep the original images through publication. Retire obsolete owned controller tags under the existing reference checks.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `release-management` — permit reviewed forward controller upgrades and define when current-release recovery is safe.
- `controller-convergence` — check the version appropriate to each side of controller replacement.

## Impact

Update the controller pins and lockfile, SSH deployer and settings checks, operator guidance, focused tests and existing VM fixtures. Keep the four deployment commands and both CI suites. No backup, restore, new VM, provider upgrade, BB Box repin, thread sampling redesign or NAS-specific procedure.
