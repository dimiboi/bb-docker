# Worker Lifecycle Specification

## Purpose

Define when deployment can manage, replace or recover a worker while preserving its mounted home, machine identity and files.

## Requirements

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

### Requirement: Image tools remain available under a mounted home

Deployment-owned tools, launchers and sandbox policies SHALL remain available from system paths. The provider CLIs and BB machine app managed by BB in the home SHALL be treated as runtime inventory.

#### Scenario: Rebuild reuses an existing home

- **WHEN** a new worker image starts with the existing home mounted
- **THEN** status reports the installed provider CLI versions and the operator checks the actual machine app version without assuming an image rebuild updated either
- **AND** missing provider commands and unrecognized versions appear as `unavailable`

#### Scenario: Personal skills already exist

- **WHEN** startup makes image-provided OpenSpec skills available in the mounted home
- **THEN** it links missing entries and leaves existing personal files in place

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

