# Backup and Restore Specification

## Purpose

Define the state a verified backup preserves and the conditions for restoring it after data loss or failure.

## Requirements

### Requirement: Backups preserve essential deployment state

Backups SHALL capture consistent controller data, including database recovery files, attachments, identity, credentials, plugin state and installed plugin sources. They SHALL preserve private deployment configuration, engine TLS material, current and previous release state, and mounted worker home state, including machine identity, credentials, sessions, thread storage and unpushed work. They SHALL include development engine data when the engine volume contains containers or application volumes. They SHALL exclude documented regenerable caches, diagnostics and package directories, along with recursive copies of backup and maintenance data.

#### Scenario: An installed plugin loads from a source cache

- **WHEN** the controller backup captures installed plugins
- **THEN** it includes their installed sources even when stored in a cache directory

#### Scenario: A managed home needs protection

- **WHEN** the operator backs up a managed worker
- **THEN** the verified backup captures essential mounted-home state because BB Box snapshots are unavailable for managed workers

#### Scenario: The engine contains application state

- **WHEN** the engine volume contains containers or application volumes
- **THEN** backup pauses the engine for capture and restore includes the recorded engine data

#### Scenario: The engine holds only unused image layers

- **WHEN** the development engine volume has neither containers nor application volumes
- **THEN** the backup skips the engine volume, records the reason and leaves it untouched during restore

### Requirement: Service image archives are optional

Every backup SHALL record the required image IDs and tags. State backups SHALL omit image archives by default and SHALL include archived release and worker images when explicitly requested.

#### Scenario: An image-free backup depends on a missing local image

- **WHEN** the operator selects a backup without image archives and a required image ID is unavailable locally
- **THEN** restore refuses to proceed and reports the missing prerequisite

### Requirement: Backups verify the capture before publication

Backup SHALL check available space and, when the controller is reachable, validate idleness before stopping services. It SHALL report projected size, image inclusion, engine volume inclusion and expected downtime scope before capture. It SHALL capture the included state with writes paused, restart affected services in safe order and keep the backup private on persistent storage. Compression and full verification can run after restart. Publication SHALL require verification of checksums, archive integrity, paths, ownership, permissions and filesystem metadata, including readback of captured volumes. The manifest SHALL describe the captured state without exposing secret values.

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
