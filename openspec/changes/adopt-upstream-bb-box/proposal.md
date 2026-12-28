# Proposal

## Why

Upstream [BB Box v0.6.1](https://github.com/ahkohd/bb-box/releases/tag/v0.6.1) supports the unprivileged worker, persistent Docker home and guarded rebuilds this deployment needs. The existing installation already runs that release, but the repository still requires the fork and maintains a separate migration for homes stored in the container.

## What Changes

- Pin the BB plugin, worker image sources and VM fixtures to the same reviewed upstream commit. Verify the source archive before building and record upstream provenance in the image.
- **BREAKING** Managed deployments require the exact upstream Git source and revision. Install it on fresh setups and reuse it on matching installations. Refuse incompatible plugins without removing them or changing their records.
- **BREAKING** Retire `just migrate-worker`, its copy and resume logic, and the disposable guest dedicated to migration. Before rebuild or recovery, check the home and container against the live BB Box installation ID and reject mounts that hide home data.
- Exercise stopped-worker recovery in the regular managed VM lifecycle. Keep fast and full verification, including restore and replacement checks.
- Test the first deployment with an upstream plugin, a fork-pinned current release and the existing worker on its old image. Limit changes before the source check during recovery and document how to handle an interrupted first deployment.
- **BREAKING** Require a recorded plugin match before restoring a worker through a captured release. Keep incompatible or unverifiable backups, including older captures without evidence, for manual recovery only.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `release-management` — Bound the changes recovery and rollback can make before verifying the selected release's plugin pin.
- `backup-restore` — Record compatibility with the captured current release and refuse unsafe restores before disturbing live services.
- `worker-lifecycle` — Align plugin and worker provenance, verify home ownership and mount coverage, and retire home migration.
- `vm-verification` — Replace interrupted migration scenarios with upstream source checks and recovery of an existing managed worker.

## Impact

Changes affect deployment commands, worker builds, backup manifests, VM fixtures, offline tests and operator documentation. BB stays at 0.52.0. A new worker image can trigger a guarded rebuild using the same box, enrollment and home. Backup schema 1 gains an optional checksummed observation. Controller-only operation, backup retention, security policy and engine topology stay unchanged. The one-time plugin transition is complete. Production deployment remains a separate owner operation.
