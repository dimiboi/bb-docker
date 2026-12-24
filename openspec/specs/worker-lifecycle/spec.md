# Worker Lifecycle Specification

## Purpose

Define when deployment can take responsibility for a worker, replace its container or resume a home migration without losing the worker's identity or files.

## Requirements

### Requirement: Worker management depends on installation history

Deployment SHALL manage a fresh worker by default and leave an existing installation unmanaged until explicit opt-in. After the first successful managed release, deployment MUST refuse to abandon the worker.

#### Scenario: Fresh installation uses the default

- **WHEN** a fresh deployment proceeds without an opt-out
- **THEN** deployment installs the pinned BB Box plugin and creates a worker with its own home volume

#### Scenario: Controller-only installation

- **WHEN** the operator opts out before first deployment
- **THEN** deployment sets up the controller without managing a worker

#### Scenario: Adoption requires a known worker

- **WHEN** automatic identification is ambiguous during adoption
- **THEN** the operator MUST explicitly select the intended box before proceeding

#### Scenario: Incompatible installed plugin

- **WHEN** the installed BB Box revision has no supported state-preserving upgrade to the required revision
- **THEN** the operator MUST leave the installation unmanaged and retain the installed plugin and its records

#### Scenario: Adoption cannot be undone by rollback

- **WHEN** the rollback target predates the first successful managed release
- **THEN** rollback is blocked and undoing adoption requires a separate restore from backup

### Requirement: Work must be idle before service changes

Deployment SHALL block service changes, including worker replacement, while threads are active or queued. It SHALL recheck idleness and worker identity after the pre-deploy backup.

#### Scenario: Hidden work queues during backup

- **WHEN** the post-backup check finds a queued thread even though it is hidden
- **THEN** deployment stops before applying the service change

### Requirement: Size changes preserve the existing box

Deployment SHALL resize the existing box through BB Box without forcing a change or implicitly restarting it. It SHALL verify size after creation or rebuild and show the effective host memory reserve during preview, application and status reporting.

#### Scenario: Resize needs a restart

- **WHEN** BB Box reports that the requested resize requires a restart
- **THEN** deployment fails with an explicit message without restarting the worker

### Requirement: Image and effective seccomp changes require rebuild

The plan SHALL preview managed worker changes against the candidate and status SHALL report drift against the deployed release. A change in worker image ID or effective seccomp policy SHALL require a BB Box rebuild that preserves the box, BB machine identity, checkouts, sign-ins and client certificates.

#### Scenario: Policy changes with the same image

- **WHEN** a managed deployment applies a changed effective seccomp policy to an eligible worker
- **THEN** the container is replaced and checks confirm the expected image, enforced sandbox policies, mounted home with its files intact and original machine enrollment

### Requirement: The mounted home determines replacement eligibility

Before ordinary replacement, deployment MUST establish that the pinned BB Box version supports home volumes and the worker actually uses its own volume for its home. Adoption and explicit box selection alone establish neither the mount nor eligibility for replacement. Ordinary deployment MUST NOT bypass a pending migration.

#### Scenario: A volume exists alongside a legacy home

- **GIVEN** home volumes are enabled and a volume exists
- **WHEN** the authoritative home remains in the container's writable layer
- **THEN** ordinary deployment stops until the legacy home is migrated and verified

#### Scenario: Ordinary recovery of a stopped managed worker

- **WHEN** recovery needs to start a stopped managed worker
- **THEN** it starts the worker through BB Box only with known ownership, its own mounted home, matching enrollment and no incomplete migration

### Requirement: Migration verifies the copy before replacement

For a compatible legacy installation, the operator MUST back up the installation before migration. Migration SHALL apply the reviewed release including controller settings, stop the worker through BB Box, privately archive its home and restore the archive to the box's own volume.

#### Scenario: Copy qualifies for rebuild

- **WHEN** migration compares the restored contents, ownership, permissions and links with the source
- **THEN** only a verified copy qualifies for a private receipt and subsequent rebuild
- **AND** completion requires the expected image, mounted volume and original machine identity

### Requirement: Interrupted migration resumes only from verified state

The operator SHALL retain the remaining worker and volume, release images and private migration files. A retry MUST use the same commit and verify the receipt before resuming automatically.

#### Scenario: Interruption before replacement

- **WHEN** a verified receipt exists and the original worker remains stopped
- **THEN** migration rechecks the source and copy before replacement and requires manual review if the source changed or the copy differs

#### Scenario: Interruption after replacement

- **WHEN** the replacement already exists
- **THEN** migration verifies its lineage before resuming startup and requires manual review for unproven lineage or mismatched machine identity
- **AND** the operator MUST NOT discard an active replacement's home to repeat the copy

#### Scenario: Partial volume lacks a valid receipt

- **WHEN** an interrupted copy has no verified receipt
- **THEN** recovery stops for manual review
- **AND** the operator may free the volume name only after establishing that the original remains authoritative and independently preserving and verifying the partial volume

### Requirement: Image tools remain available under a mounted home

Deployment-owned tools, launchers and sandbox policies SHALL remain available from system paths. The provider CLIs and BB machine app managed by BB in the home SHALL be treated as runtime inventory.

#### Scenario: Rebuild reuses an existing home

- **WHEN** a new worker image starts with the existing home mounted
- **THEN** status reports the installed provider CLI versions and the operator checks the actual machine app version without assuming an image rebuild updated either
- **AND** missing provider commands and unrecognized versions appear as `unavailable`

#### Scenario: Personal skills already exist

- **WHEN** startup makes image-provided OpenSpec skills available in the mounted home
- **THEN** it links missing entries and leaves existing personal files in place

