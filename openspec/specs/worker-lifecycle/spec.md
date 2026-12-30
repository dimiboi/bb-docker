# Worker Lifecycle Specification

## Purpose

Define when deployment can manage, replace or recover a worker while preserving its mounted home, machine identity and files.

## Requirements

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

A managed release SHALL pin the controller's BB Box plugin and worker setup to one version, full commit from `https://github.com/ahkohd/bb-box.git` and archive SHA-256. Both builds MUST verify the archive before extraction and identify the source in the images. Managed checks MUST verify the exact registered path `path:/opt/bb-box`, running version and controller image provenance against the release being inspected.

#### Scenario: Existing upstream installation matches

- **GIVEN** an existing worker uses a running plugin with the verified path, live version and image provenance
- **WHEN** the operator previews and deploys a release using that pin
- **THEN** deployment reuses the installed plugin without removing, reinstalling or repinning it
- **AND** on first opt-in, a different worker image requires a reported difference and refusal before live changes
- **AND** after verified management, a worker image change follows the ordinary guarded rebuild path and preserves the installation, box, machine and home

#### Scenario: Source identity is incomplete or inconsistent

- **WHEN** an installed plugin has an ambiguous identity, an unexpected source, a mismatched running version or unverified image provenance
- **THEN** managed preview and deployment reject the mismatch before changing the plugin or worker
- **AND** matching a version string or commit alone cannot authorize a different source

#### Scenario: Worker source archive differs from the reviewed digest

- **WHEN** the downloaded setup archive fails checksum verification
- **THEN** the build stops before extracting sources or building an image
- **AND** the running worker and current release remain unchanged

#### Scenario: Controller plugin archive differs from the reviewed digest

- **WHEN** the downloaded plugin archive fails checksum verification
- **THEN** the controller build stops before extraction or dependency installation
- **AND** the running installation and current release remain unchanged

#### Scenario: Registration metadata lags a successful upgrade

- **WHEN** the stored version is older but the path, running version, image identity and source match the selected release
- **THEN** deployment accepts the effective version and leaves the registration intact
- **AND** an old or unavailable running version after startup cannot pass on the strength of registration metadata alone

### Requirement: Worker management preserves the enrolled installation

Deployment SHALL manage a fresh worker by default and leave an existing installation unmanaged until explicit opt-in. After the first successful managed release, deployment MUST refuse to abandon the worker.

#### Scenario: Fresh installation uses the default

- **WHEN** a fresh deployment proceeds without an opt-out
- **THEN** deployment registers the bundled path once, configures BB Box and verifies the running plugin before creating an unprivileged worker with its own home volume

#### Scenario: Controller-only installation

- **WHEN** the operator opts out before first deployment
- **THEN** deployment sets up the controller without registering BB Box or managing a worker

#### Scenario: Adoption requires a known worker

- **WHEN** automatic identification is ambiguous during adoption
- **THEN** the operator MUST explicitly select the intended box before proceeding

#### Scenario: First adoption cannot safely change the worker

- **WHEN** first management of an existing worker would require a replacement, resize, start, BB Box configuration change or newly managed controller setting write
- **THEN** the plan reports the difference and deployment refuses before changing the installation
- **AND** missing evidence of the expected image or policy cannot be treated as a match

#### Scenario: The existing worker matches

- **WHEN** the selected worker, exact image, policy, ownership, enrollment and newly managed settings already match
- **THEN** deployment may record the existing worker without changing it or those settings
- **AND** subsequent managed updates may change it under the usual deployment checks

#### Scenario: Incompatible installed plugin

- **WHEN** an existing installation has a Git registration, a different path or missing evidence of the managed registration
- **THEN** managed deployment refuses to install, remove or switch the plugin and preserves the installed plugin and its records
- **AND** an unmanaged installation stays unmanaged and a previously managed worker cannot be abandoned to bypass the check

#### Scenario: A later release attempts to abandon an enrolled worker

- **WHEN** deployment or recovery would replace the managed installation with another box, home or enrollment or disable worker management
- **THEN** it refuses the transition and preserves existing state

### Requirement: Service changes require fresh idle and identity checks

Deployment SHALL block service changes while threads are active or queued, including hidden work. It MUST recheck idleness, worker identity, home ownership and network identity after lengthy preparation and before disruptive changes whenever the controller is reachable.

#### Scenario: Hidden work queues during a build

- **WHEN** a hidden thread queues work after preview but before service replacement
- **THEN** deployment stops before applying the change and leaves the current release selected

#### Scenario: Worker identity changes during preparation

- **WHEN** the observed box, enrolled machine, installation or home no longer matches
- **THEN** deployment refuses replacement and preserves the original recovery inputs

### Requirement: Existing thread data remains accessible across deployment

A managed update SHALL reconnect the same enrolled machine and preserve its verified home. Deployment SHALL verify continuity of existing thread IDs and associations, including hidden and archived threads, and sample readable history, uploads and applicable thread storage. Checks MUST keep private content and credentials out of logs.

#### Scenario: The controller or worker is replaced

- **GIVEN** ordinary, hidden and archived threads exist with uploaded attachments and files in worker thread storage
- **WHEN** the candidate is verified
- **THEN** pre-existing threads retain project, environment, host, visibility and archive associations, including exposed attached environments
- **AND** representative historical events, including archived history, remain accessible and sampled attachment and storage bytes match the pre-change observations

#### Scenario: Health succeeds but data access fails

- **WHEN** an inventory is incomplete, an existing thread disappears, a sampled event cannot be read, or sampled files are missing, unreadable or changed
- **THEN** deployment fails verification, retains the current recovery resources and identifies the failed check without exposing content

#### Scenario: There is no sample for a category

- **WHEN** successful discovery establishes that a category has no applicable items
- **THEN** deployment may skip that category and must still verify all applicable data and services without creating synthetic user state

#### Scenario: Retrying a failed verification

- **GIVEN** the original private observations were saved before changing services and a sampled upload disappeared
- **WHEN** the operator retries deployment or recovers after failure or interruption
- **THEN** the same original associations, history and file samples remain mandatory until publication or recovery verifies them
- **AND** an unavailable original sample prevents success even if a new inventory would have omitted it

#### Scenario: An interrupted apply loses its comparison record

- **GIVEN** independent durable evidence identifies an unfinished live change
- **WHEN** deploy or recover finds the entire pending record missing, inconsistent or bound to a different attempt, installation or starting release
- **THEN** it stops for operator review before further live changes, publication or retirement, even with the controller offline
- **AND** it must not start a new comparison or treat the interruption as a fresh outage

#### Scenario: Recovery begins with an unavailable service

- **WHEN** a new recovery starts offline without a pending deployment and cannot observe some data before restarting the verified service
- **THEN** it checks available prior evidence and restored access and reports the limits of comparison without claiming unobserved continuity

#### Scenario: A completed attempt is followed by an independent outage

- **WHEN** publication or full verified recovery has durably completed and a service later becomes unavailable
- **THEN** recovery can recognize completion even if removal of the old comparison was interrupted
- **AND** the new outage does not depend on retaining the completed attempt's samples
