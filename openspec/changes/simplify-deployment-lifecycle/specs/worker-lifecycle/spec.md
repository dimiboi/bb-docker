# Worker lifecycle delta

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
- **THEN** pre-existing threads retain project, environment, host and archive associations
- **AND** representative historical events, including archived history, remain accessible and sampled attachment and storage bytes match the pre-change observations

#### Scenario: Health succeeds but data access fails

- **WHEN** an inventory is incomplete, an existing thread disappears, a sampled event cannot be read, or sampled files are missing, unreadable or changed
- **THEN** deployment fails verification, retains the current recovery resources and identifies the failed check without exposing content

#### Scenario: There is no sample for a category

- **WHEN** successful discovery establishes that a category has no applicable items
- **THEN** deployment may skip that category and must still verify all applicable data and services without creating synthetic user state

#### Scenario: Recovery begins with an unavailable service

- **WHEN** recovery could not observe some data before restarting the verified service
- **THEN** it checks available prior evidence and restored access and reports the limits of comparison without claiming unobserved continuity

## REMOVED Requirements

### Requirement: Worker management depends on installation history

**Reason**: The former adoption boundary relied on rollback targets and full restore.

**Migration**: Retain explicit adoption and enforce the existing enrollment on every subsequent deployment and recovery.

### Requirement: Work must be idle before service changes

**Reason**: The former second check depended on a mandatory backup that no longer runs.

**Migration**: Check after preparation and immediately before disruptive operations, including hidden queues.
