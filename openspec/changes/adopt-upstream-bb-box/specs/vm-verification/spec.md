# VM Verification Delta

## ADDED Requirements

### Requirement: Both suites verify the upstream BB Box source

Each VM suite SHALL verify the installed plugin's requested Git source and resolved commit against the reviewed upstream pin. Neither suite establishes an in-place upgrade from an incompatible plugin.

#### Scenario: A different source provides a working box

- **WHEN** BB Box responds but the installed source or revision differs from the expected pin
- **THEN** verification fails even if the worker connects

### Requirement: Fast coverage uses a reduced worker with a mounted home

The fast suite SHALL exercise controller replacement, stopped-controller recovery, rollback and cold boot in one disposable guest with an unmanaged reduced worker and its own mounted home volume. It MUST use the startup scripts from the pinned upstream plugin. The fast suite does not establish a full worker build.

#### Scenario: Fast guest completes the release lifecycle

- **WHEN** the suite replaces and recovers the controller, rolls back and cold boots the guest
- **THEN** the reduced worker reconnects with its original box, enrollment, mounted home and persistent data
- **AND** the suite checks rootless engine access without requiring a second migration guest

## MODIFIED Requirements

### Requirement: Full coverage includes managed replacement and restore

The full suite SHALL start with a fresh managed Ubuntu worker, check replacement on image change and exercise recovery and rollback independently after controller drift and a failed worker build. It SHALL also verify the image's upstream source and revision and exercise recovery of a stopped managed worker on an unchanged release.

#### Scenario: Fresh managed installation uses a consistent revision

- **WHEN** the full suite completes a fresh managed deployment
- **THEN** the worker image identifies the reviewed upstream repository and the same commit as the installed plugin

#### Scenario: Managed worker is stopped

- **GIVEN** a healthy managed worker with a persistent home marker and rootless engine access
- **WHEN** the suite stops the worker through BB Box and recovers the unchanged release
- **THEN** the same container and image reconnect under the same box and BB machine identity
- **AND** the original home volume, marker and rootless engine access through mutual TLS survive

#### Scenario: Worker image changes

- **WHEN** the changed image replaces the worker container
- **THEN** the suite checks continuity of the box, machine and home

#### Scenario: An excluded cache marker exists before manual backup

- **GIVEN** the suite writes an excluded cache marker before taking the manual backup
- **WHEN** the suite prepares to restore that backup after deploying a changed release
- **THEN** it first checks that the backup records a BB Box source match bound to the captured current release
- **AND** it restores the backup and checks the narrowed home exclusions and omitted image archives, restored release, controller health, machine identity and files
- **AND** the marker must contain the same bytes after restore and the pre-restore snapshot must survive
- **AND** the VM leaves the marker unchanged between backup and restore. The separate offline check in `tests/test_backup.py` covers preservation of live content changed after backup.

## REMOVED Requirements

### Requirement: Fast coverage includes interrupted legacy migration

**Reason**: The deployment no longer copies writable-layer homes or resumes interrupted migrations.
**Migration**: Keep the reduced worker controller lifecycle in the fast suite. Move stopped-worker recovery to the full managed lifecycle and check refusal of unsupported homes in offline tests.
