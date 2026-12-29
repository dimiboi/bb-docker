# VM verification delta

## MODIFIED Requirements

### Requirement: Both suites exercise deployment and cold boot

Both suites SHALL check required sign-in, worker connectivity, enforced AppArmor, active seccomp, absence of the guest Docker socket in the worker and synthetic credential hiding. They SHALL check rootless engine access, rejection without a client certificate, Compose service communication and isolation of the application from the controller.

#### Scenario: Work is queued before upgrade

- **WHEN** a scheduled thread blocks an upgrade
- **THEN** each suite checks that containers and the current release remain unchanged before removing the thread and retrying

#### Scenario: Deployment repeats or a build fails

- **WHEN** the same deployment is applied again
- **THEN** each suite checks that container identities, start times and release metadata remain stable without a backup or rebuild
- **AND** a subsequent deliberate build failure must leave the successful release selected with its recovery images intact

#### Scenario: First engine activation fails after creation

- **GIVEN** a verified installation without engine images in current and provisioned engine credentials
- **WHEN** each suite interrupts first activation after engine creation but before same-revision publication and runs recover
- **THEN** the verified services and worker return with current unchanged and activation reported pending
- **AND** retrying deployment verifies rootless mutual TLS access with the original credentials, daemon identity and volume marker and publishes the engine and loader IDs
- **AND** a repeat leaves service starts and release metadata unchanged

#### Scenario: Guest starts after shutdown

- **WHEN** the guest cold boots
- **THEN** each suite checks the same containers return, the worker reconnects, controller and development volume markers survive and worker and application probes still succeed

#### Scenario: Cleanup is interrupted after publication

- **WHEN** cleanup of superseded resources stops partway through a verified upgrade
- **THEN** repeating deployment completes eligible cleanup without changing the running services or current selection
- **AND** checks confirm that unrelated host resources, pre-existing backup markers, live bind sources and development engine workloads survive

## ADDED Requirements

### Requirement: Full coverage proves managed replacement and current recovery

The full suite SHALL begin with a fresh managed Ubuntu worker and verify provenance, recovery of stopped services, worker replacement, access to existing work and safe cleanup. It MUST exercise failed preparation and partial application separately from successful publication.

#### Scenario: Fresh managed installation uses a consistent revision

- **WHEN** the full suite deploys the pinned upstream plugin and worker
- **THEN** the worker image identifies the reviewed origin and the same commit as the plugin

#### Scenario: An existing upstream release upgrades in place

- **GIVEN** a separate full-suite guest installed by the pinned pre-change deployer with a managed upstream worker and a null predecessor
- **WHEN** the implementation commit fails before publication, recovers the baseline and then successfully deploys
- **THEN** the suite verifies the baseline release files, exact images and worker receipt remain usable through recovery
- **AND** the installation, box, machine, home volume, controller and home markers and plugin source survive recovery and upgrade
- **AND** repeating the upgraded deployment preserves container IDs, start times and release metadata

#### Scenario: Managed worker is stopped

- **WHEN** recovery starts a stopped managed worker on the unchanged release
- **THEN** the same container, image, box, machine, home marker and original rootless engine over mutual TLS are verified

#### Scenario: A build fails or a partial apply cannot verify

- **WHEN** an intentional build failure or a failure after a service change prevents publication
- **THEN** current and its exact images remain available
- **AND** recovery repairs the partial apply with the existing enrollment, persistent state and enforced policies

#### Scenario: Worker image changes

- **GIVEN** ordinary, hidden and archived fixture threads with BB history, a real upload of synthetic bytes and a file in the enrolled worker’s thread storage
- **WHEN** BB Box replaces the worker on a changed image
- **THEN** the suite checks the same box, installation, enrolled machine and mounted home with a readable archived event, preserved associations and matching bytes read from the upload and worker file
- **AND** the verified deployment retires obsolete unreferenced deployment images and receipts while preserving the nested engine's image and data

#### Scenario: A sampled file becomes inaccessible

- **WHEN** the suite makes an expected synthetic file unavailable during verification while service health succeeds
- **THEN** publication and old-image retirement are blocked
- **AND** a retry with the file still missing must fail against the original sample
- **AND** restoring the original file allows recovery or deployment to verify continuity

### Requirement: Fast coverage proves controller replacement and recovery

The fast suite SHALL exercise controller replacement, stopped-controller recovery and cold boot using a reduced unmanaged worker with a mounted home and startup scripts from the pinned upstream plugin.

#### Scenario: Fast guest completes the release lifecycle

- **WHEN** the suite replaces and recovers the controller and cold boots the guest
- **THEN** the worker reconnects with the original box, enrollment, mounted home and persistent data, with no backup or predecessor operation

## REMOVED Requirements

### Requirement: Full coverage includes managed replacement and restore

**Reason**: Full-state restore and rollback are retired.

**Migration**: Exercise replacement, current recovery and data continuity in the existing full guest.

### Requirement: Fast coverage uses a reduced worker with a mounted home

**Reason**: The previous fast lifecycle required rollback.

**Migration**: Retain the reduced worker and verify recovery of the currently selected controller.
