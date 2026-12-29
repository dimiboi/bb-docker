# Worker lifecycle delta

## MODIFIED Requirements

### Requirement: Managed BB Box and worker builds share upstream provenance

A managed release SHALL pin the plugin and worker setup sources to the same reviewed full commit from `https://github.com/ahkohd/bb-box.git`. It MUST verify both the requested Git source and resolved revision through BB. Managed worker builds MUST verify the source archive's pinned SHA-256 before extraction and identify the upstream repository and revision in the image.

#### Scenario: Existing upstream installation matches

- **GIVEN** an existing worker uses a running plugin with the exact requested and resolved upstream pin
- **WHEN** the operator previews and deploys a release using that pin
- **THEN** deployment reuses the installed plugin without removing, reinstalling or repinning it
- **AND** on first opt-in, a different worker image requires a reported difference and refusal before live changes
- **AND** after verified management, a worker image change follows the ordinary guarded rebuild path and preserves the installation, box, machine and home

#### Scenario: Source identity is incomplete or inconsistent

- **WHEN** an installed plugin has an ambiguous identity, a different requested source or a different resolved revision
- **THEN** managed preview and deployment reject the mismatch before changing the plugin or worker
- **AND** matching a version string or commit alone cannot authorize a different source

#### Scenario: Worker source archive differs from the reviewed digest

- **WHEN** the downloaded setup archive fails checksum verification
- **THEN** the build stops before extracting sources or building an image
- **AND** the running worker and current release remain unchanged

## ADDED Requirements

### Requirement: Worker management preserves the enrolled installation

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

#### Scenario: First adoption cannot safely change the worker

- **WHEN** first management of an existing worker would require a replacement, resize, start, BB Box configuration change or newly managed controller setting write
- **THEN** the plan reports the difference and deployment refuses before changing the installation
- **AND** missing evidence of the expected image or policy cannot be treated as a match

#### Scenario: The existing worker matches

- **WHEN** the selected worker, exact image, policy, ownership, enrollment and newly managed settings already match
- **THEN** deployment may record the existing worker without changing it or those settings
- **AND** subsequent managed updates may change it under the usual deployment checks

#### Scenario: Incompatible installed plugin

- **WHEN** an existing installation uses an incompatible BB Box pin
- **THEN** managed deployment refuses to switch the source or revision and preserves the installed plugin and its records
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

## REMOVED Requirements

### Requirement: Worker management depends on installation history

**Reason**: The former adoption boundary relied on rollback targets and full restore.

**Migration**: Retain explicit adoption and enforce the existing enrollment on every subsequent deployment and recovery.

### Requirement: Work must be idle before service changes

**Reason**: The former second check depended on a mandatory backup that no longer runs.

**Migration**: Check after preparation and immediately before disruptive operations, including hidden queues.
