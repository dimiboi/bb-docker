# Worker Lifecycle Delta

## ADDED Requirements

### Requirement: Managed BB Box and worker builds share upstream provenance

A managed release SHALL pin the plugin and worker setup sources to the same reviewed full commit from `https://github.com/ahkohd/bb-box.git`. It MUST verify both the requested Git source and resolved revision through BB. Managed worker builds MUST verify the source archive's pinned SHA-256 before extraction and identify the upstream repository and revision in the image.

#### Scenario: Existing upstream installation matches

- **GIVEN** an existing worker uses a running plugin with the exact requested and resolved upstream pin
- **WHEN** the operator previews and deploys a release using that pin
- **THEN** deployment reuses the installed plugin without removing, reinstalling or repinning it
- **AND** a worker image change follows the ordinary guarded rebuild path and preserves the installation, box, machine and home

#### Scenario: Source identity is incomplete or inconsistent

- **WHEN** an installed plugin has an ambiguous identity, a different requested source or a different resolved revision
- **THEN** managed preview and deployment reject the mismatch before changing the plugin or worker
- **AND** matching a version string or commit alone cannot authorize a different source

#### Scenario: Worker source archive differs from the reviewed digest

- **WHEN** the downloaded setup archive fails checksum verification
- **THEN** the build stops before extracting sources or building an image
- **AND** the running worker and current release remain unchanged

## MODIFIED Requirements

### Requirement: Worker management depends on installation history

Deployment SHALL manage a fresh worker by default and leave an existing installation unmanaged until explicit opt-in. After the first successful managed release, deployment MUST refuse to abandon the worker.

#### Scenario: Fresh installation uses the default

- **WHEN** a fresh deployment proceeds without an opt-out
- **THEN** deployment installs and verifies the pinned upstream BB Box plugin and creates an unprivileged worker with its own home volume

#### Scenario: Controller-only installation

- **WHEN** the operator opts out before first deployment
- **THEN** deployment sets up the controller without managing a worker

#### Scenario: Adoption requires a known worker

- **WHEN** automatic identification is ambiguous during adoption
- **THEN** the operator MUST explicitly select the intended box before proceeding

#### Scenario: Incompatible installed plugin

- **WHEN** an existing installation uses an incompatible BB Box pin
- **THEN** managed deployment refuses to switch the source or revision and preserves the installed plugin and its records
- **AND** an unmanaged installation stays unmanaged and a previously managed worker cannot be abandoned to bypass the check

#### Scenario: Adoption cannot be undone by rollback

- **WHEN** the rollback target predates the first successful managed release
- **THEN** rollback is blocked and undoing adoption requires a separate restore from backup

### Requirement: The mounted home determines replacement eligibility

Before rebuild or managed recovery, deployment MUST verify home-volume support, the live BB Box installation ID, matching worker and volume ownership, and the recorded enrollment. Exactly one writable `bbbox-<box-id>-home` volume MUST expose its root at `/home/box` without overlapping mounts. Explicit selection and adoption MUST NOT bypass these checks. Deployment SHALL provide no command to copy or resume a container home migration.

#### Scenario: A volume exists alongside a legacy home

- **GIVEN** home volumes are enabled and a volume exists
- **WHEN** the authoritative home remains in the container's writable layer
- **THEN** managed deployment refuses replacement and leaves the container and volume intact

#### Scenario: Mount or ownership cannot be verified

- **WHEN** the home mount is ambiguous, read-only, exposes only a volume subdirectory, has the wrong type or name, or lacks matching ownership labels
- **THEN** managed deployment rejects the worker before rebuilding it or starting it through recovery

#### Scenario: Docker labels agree but belong to another installation

- **WHEN** the worker and volume agree on an installation ID but it differs from the live BB Box ID or that ID cannot be verified
- **THEN** deployment refuses to rebuild or start the worker even if the box name and home volume name match

#### Scenario: An additional mount hides part of the home

- **GIVEN** the expected volume is mounted at `/home/box` with matching installation, box and home labels
- **WHEN** another mount, including a temporary filesystem, covers that same path, an ancestor or any descendant
- **THEN** deployment refuses to rebuild or start the worker and preserves all mounts and data
- **AND** a distinct sibling such as `/home/box-tools` alone does not trigger this refusal

#### Scenario: First adoption encounters an unfinished copy

- **WHEN** an existing migration receipt indicates an unfinished copy during first adoption
- **THEN** deployment stops for manual review and leaves both the worker and saved state untouched

#### Scenario: Ordinary recovery of a stopped managed worker

- **WHEN** recovery needs to start a stopped managed worker
- **THEN** it starts the worker through BB Box only with known ownership, its own verified mounted home and matching enrollment
- **AND** if the image and effective policy already match, the same worker container reconnects

## REMOVED Requirements

### Requirement: Migration verifies the copy before replacement

**Reason**: Supported workers already use their own mounted homes. The release no longer offers `just migrate-worker`.
**Migration**: Preserve the original container and independently back up a writable-layer home. Establish a verified volume-backed worker outside deployment before adoption.

### Requirement: Interrupted migration resumes only from verified state

**Reason**: Deployment no longer performs or resumes home copies.
**Migration**: Preserve the original worker, any replacement, volumes, images and private recovery files for manual review. Do not discard or overwrite either copy.
