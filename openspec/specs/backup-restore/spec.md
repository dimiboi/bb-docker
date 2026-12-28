# Backup and Restore Specification

## Purpose

Define the state a verified backup preserves and the conditions for restoring it after data loss or failure.

## Requirements

### Requirement: Backups preserve essential deployment state

Backups SHALL capture consistent controller data, including database recovery files, attachments, identity, credentials, plugin state and installed sources. They SHALL preserve private configuration, engine TLS material, current and previous release state and essential mounted-home data. They SHALL exclude documented regenerable caches, diagnostics and package directories and avoid recursive capture of backups and maintenance data.

#### Scenario: Worker projects contain unpublished changes

- **WHEN** backup captures the mounted worker home
- **THEN** it MUST retain machine identity, credentials, sessions, thread storage and unpushed work in included project directories

#### Scenario: Pending edits are in an excluded linked worktree

- **WHEN** a BB linked worktree resides under the excluded `.bb-machines/*/plugins/` tree
- **THEN** its pending edits are outside the archive despite the guide's intent to protect unpushed work
- **AND** the operator must preserve them separately. Restore can merge excluded files from a surviving home volume, but the backup alone cannot recover them after volume loss.

#### Scenario: An installed plugin loads from a source cache

- **WHEN** the controller backup captures installed plugins
- **THEN** it includes their installed sources even when stored in a cache directory

#### Scenario: A managed home needs protection

- **WHEN** the operator backs up a managed worker
- **THEN** the verified backup captures essential mounted-home state because BB Box snapshots are unavailable for managed workers

#### Scenario: The engine contains application state

- **WHEN** the engine volume contains containers or application volumes
- **THEN** backup SHALL pause the engine and capture its volume, and restore SHALL include the recorded engine data

#### Scenario: The engine holds only unused image layers

- **WHEN** the development engine volume has neither containers nor application volumes
- **THEN** the backup skips the engine volume, records the reason and leaves it untouched during restore

### Requirement: Service image archives are optional

Every backup SHALL record the required image IDs and tags. State backups SHALL omit image archives by default and SHALL include archived release and worker images when explicitly requested.

#### Scenario: An image-free backup depends on a missing local image

- **WHEN** the operator selects a backup without image archives and a required image ID is unavailable locally
- **THEN** restore refuses to proceed and reports the missing prerequisite

### Requirement: Backups verify the capture before publication

Backup SHALL check space before stopping services. Manual backups and ordinary pre-deploy captures SHALL also check for idle work when the controller is reachable. Backup SHALL pause writes for capture, restart affected services in safe order and keep backups private on persistent storage. Compression and full verification may follow restart. Publication MUST wait for verification.

#### Scenario: Operator reviews the capture scope

- **WHEN** backup prepares to stop services
- **THEN** it SHALL report projected size, image and engine volume inclusion and expected downtime scope

#### Scenario: Backup is ready for publication

- **WHEN** backup verifies captured state
- **THEN** it MUST check checksums, archive integrity, paths, ownership, permissions and filesystem metadata and read back captured volumes
- **AND** the manifest MUST describe the captured state without exposing secret values

#### Scenario: Capture fails after services stop

- **WHEN** backup cannot capture the required state
- **THEN** it restarts the services it stopped and does not advertise an incomplete backup

#### Scenario: Restart verification fails after a valid capture

- **WHEN** capture verification succeeds but restart verification fails
- **THEN** the verified backup is published and retained, and the restart failure is reported

#### Scenario: A new automatic pre-deploy backup is verified

- **WHEN** the new automatic backup qualifies for publication
- **THEN** retention keeps the three newest automatic pre-deploy backups and leaves manual backups and pre-restore snapshots for deliberate removal
- **AND** the backup reports its ID, archive size, observed downtime and any pruning

### Requirement: Restore requires an exact verified backup and a verified pre-restore snapshot

Restore MUST require the exact backup ID and validate access permissions, manifest, checksums, archive paths and integrity before overwriting state. It MUST first capture and verify a private snapshot of the current installation, including when that installation is broken.

#### Scenario: Restore can interrupt active work

- **WHEN** the operator prepares for a full restore
- **THEN** the operator must pause new work and ensure active and queued work has cleared before starting restore
- **AND** the pre-restore snapshot can stop the worker without an idle check, even when the controller is reachable

#### Scenario: The selected backup cannot be verified

- **WHEN** the backup ID cannot be resolved exactly or required verification fails
- **THEN** restore stops before any destructive change

#### Scenario: The current state cannot be preserved

- **WHEN** the pre-restore snapshot cannot be verified
- **THEN** restore stops and leaves the selected backup and current state untouched

### Requirement: Restore replaces captured state and preserves excluded live worker paths

Restore SHALL reinstate release metadata and pointers, configuration, TLS, controller data and included volumes while services are stopped. It SHALL preserve recorded volume labels, numeric ownership, permissions and filesystem metadata. Restore SHALL preserve and merge back excluded paths from the live worker home. A full restore discards later changes to restored state outside those preserved paths. A skipped engine volume remains untouched.

#### Scenario: An excluded cache changed after backup

- **WHEN** restore replaces the worker home
- **THEN** the live excluded cache survives alongside the restored project files

#### Scenario: Restore reaches service verification

- **WHEN** the restored services are started from the selected release and images
- **THEN** restore checks loader and service health, required sign-in, SQLite integrity, original worker enrollment and identity, worker home labels, mount and files, and rootless engine access when enabled
- **AND** any worker reconciliation or rebuild uses BB Box and the recorded worker image

#### Scenario: Restore fails after overwriting begins

- **WHEN** restore fails midway
- **THEN** the operator retains the reported pre-restore snapshot, the selected backup and the partial state for manual recovery

### Requirement: Verified captures distinguish plugin compatibility from archive integrity

When a backup includes a worker and a current release, capture SHALL record a checksummed compatibility result bound to that release. A match MUST require both the requested and resolved live BB Box sources to agree with the verified current release's declared pin. Capture SHALL distinguish a known mismatch from missing evidence and identify either as manual recovery only in the output and restore guide.

#### Scenario: A pre-deploy backup detects source drift

- **GIVEN** the installed source differs from the current release's declared pin
- **WHEN** the candidate takes its pre-deploy backup with both source fields available
- **THEN** the backup records `mismatch` against the captured current release regardless of the candidate revision
- **AND** a fully verified capture is preserved and can satisfy the pre-deploy backup requirement

#### Scenario: A source observation is unavailable

- **WHEN** the controller is offline, the declaration is absent or the source comparison cannot be established for the captured release
- **THEN** the backup records `unknown` and remains eligible for preservation subject to the ordinary capture and integrity checks
- **AND** an offline pre-restore snapshot can still protect the broken installation

#### Scenario: The previous release uses another pin

- **WHEN** both source fields match the captured current release and only the previous release declares a different pin
- **THEN** the backup records `match` for the current release

### Requirement: Worker restore through a release requires evidence of a matching source

When a selected backup contains a worker and a current release, ordinary restore MUST require a verified `match` bound to that backup's current release. It SHALL reject incompatible or unverifiable selections before taking a pre-restore snapshot or changing live state. Backups without a worker or without a current release SHALL retain their existing restore checks.

#### Scenario: A worker backup cannot prove compatibility

- **WHEN** the selected worker backup has a current release and its evidence is missing, malformed, unknown, mismatched or bound to another release
- **THEN** restore refuses the selection and directs the operator to manual recovery
- **AND** it takes no snapshot, changes no services, tags, pointers or data, and leaves the selected backup intact

#### Scenario: A compatible selection protects a broken live installation

- **GIVEN** a selected backup has a verified match for its own current release
- **WHEN** the existing installation is offline and the new pre-restore snapshot verifies with unknown compatibility
- **THEN** restore may proceed with all remaining image, state and identity checks
- **AND** the snapshot remains available for manual recovery

#### Scenario: A restore does not reconcile a worker through a release

- **WHEN** the selected backup lacks a worker or a current release
- **THEN** the absence of a plugin compatibility record alone does not block restore
