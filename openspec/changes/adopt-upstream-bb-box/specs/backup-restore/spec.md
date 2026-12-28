# Backup and Restore Delta

## ADDED Requirements

### Requirement: Verified captures distinguish plugin compatibility from archive integrity

When a backup includes a worker and a current release, capture SHALL record a checksummed compatibility result bound to that release. A match MUST require both the requested and resolved live BB Box sources to agree with the verified current release's declared pin. Capture SHALL distinguish a known mismatch from missing evidence and identify either as manual recovery only in the output and restore guide.

#### Scenario: A pre-deploy backup spans the plugin transition

- **GIVEN** BB already runs upstream but the current release still declares a different pin
- **WHEN** the upstream candidate takes its pre-deploy backup with both source fields available
- **THEN** the backup records `mismatch` against the captured current release regardless of the candidate revision
- **AND** a fully verified capture is preserved and can satisfy the pre-deploy backup requirement

#### Scenario: A source observation is unavailable

- **WHEN** the controller is offline, the declaration is absent or the source comparison cannot be established for the captured release
- **THEN** the backup records `unknown` and remains eligible for preservation subject to the ordinary capture and integrity checks
- **AND** an offline pre-restore snapshot can still protect the broken installation

#### Scenario: The previous release uses another pin

- **WHEN** both source fields match the captured current release and only the previous release requires the fork
- **THEN** the backup records `match` for the current release

### Requirement: Worker restore through a release requires evidence of a matching source

When a selected backup contains a worker and a current release, ordinary restore MUST require a verified `match` bound to that backup's current release. It SHALL reject incompatible or unverifiable selections before taking a pre-restore snapshot or changing live state. Backups without a worker or without a current release SHALL retain their existing restore checks.

#### Scenario: An older or mixed backup cannot prove compatibility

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
