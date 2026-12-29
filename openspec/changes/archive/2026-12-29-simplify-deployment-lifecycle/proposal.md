# Proposal

## Why

An ordinary update can stop a healthy installation, copy gigabytes of persistent state and retain images for a restore the owner does not use. BB already keeps thread history, uploads and worker files outside the containers that deployment replaces.

## What Changes

- **BREAKING** Remove automatic and manual backups, image archives, rotation and full restore. Remove `just backup`, `just backup-images`, `just restore` and their SSH options. Leave existing backups untouched. Their original image prerequisites may cease to be available after cleanup.
- **BREAKING** Remove `just rollback` and predecessor selection. Keep `just recover` for reapplying the verified current release after failure. A later return to compatible older software requires a reviewed deployment and may produce different images.
- Reuse the controller data bind, owned worker home, TLS paths, bridge and rootless engine volume. Leave BB version changes and destructive or incompatible migrations to separate owner maintenance.
- **BREAKING** First adoption verifies the existing worker and newly managed settings in place. It refuses changes that the unmanaged release cannot recover. Subsequent verified managed releases may resize or replace that worker.
- Verify worker reconnection, thread history including archived threads, attachment access and thread storage before publishing. Compare retries and recovery against the original observations. Protect the working images through publication.
- Automatically remove obsolete deployment-owned host image tags, release files and temporary artifacts after publication. Docker may keep shared or still-referenced images. Retry interrupted cleanup without restarting healthy services. Leave the nested daemon, host workloads, volumes and shared build cache alone.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `release-management` — publish one verified release, recover it and safely reclaim superseded resources.
- `backup-restore` — retire all requirements for repository-managed disaster recovery.
- `worker-lifecycle` — replace backup-dependent checks with checks immediately before mutation and verify access to existing work.
- `vm-verification` — prove preservation, failed deployment recovery, cleanup and repeatability in the existing guests.

## Impact

Affects the Just and SSH interfaces, host deployer, backup-only archive helpers, tests, VM fixtures, CI validation, operator documentation and repository instructions. The current rules requiring previous images and rollback must change together with the implementation. The owner handles disaster recovery independently. This change performs no production deployment, backup conversion or historical cleanup.
