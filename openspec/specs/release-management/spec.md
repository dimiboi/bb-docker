# Release Management Specification

## Purpose

Define how operators preview, apply and recover reviewed SSH releases while preserving installed state. Manual Compose lacks this release coordination, drift reporting and guarded recovery.

## Requirements

### Requirement: Managed releases use a clean committed candidate

Plan and deploy SHALL use a clean, committed HEAD. Private settings, credentials and runtime state MUST stay outside the release. Deployment SHALL apply only required changes. Production operations SHALL be limited to plan, deploy, status and recover. No operation SHALL create, require, rotate, restore or remove backups.

#### Scenario: An operator previews a reviewed commit

- **WHEN** the operator runs `just plan`
- **THEN** it reports planned changes, refusals and cleanup without building, stopping services, publishing or deleting anything

#### Scenario: A reviewed candidate changes a service

- **WHEN** the operator deploys the clean commit
- **THEN** the deployer uses that commit's source archive and applies the affected services without stopping other services for capture

#### Scenario: The deployed revision already matches

- **WHEN** managed state matches the selected revision and no cleanup is pending
- **THEN** repeat deployment leaves images, service starts, settings, release metadata and persistent state unchanged

#### Scenario: Retired commands are requested

- **WHEN** an operator requests backup, backup-images, restore, rollback or an image archive option
- **THEN** the repository offers no such recipe and rejects unsupported client and remote requests before host changes

### Requirement: Adoption preserves the existing installation

Adoption SHALL preserve the existing data bind, private configuration, service projects, bridge, sign-in, TLS, worker identity and named volumes. The deployer MUST refuse an unsafe adoption or a known destructive or incompatible state transition for separate owner maintenance.

#### Scenario: Adoption plan reveals differences

- **WHEN** the operator previews adoption
- **THEN** the plan identifies differences in overrides, resources, mounts, policies, firewall and managed settings for review

#### Scenario: The deployment root cannot use the existing state paths

- **WHEN** deployed storage, ownership or identity cannot be verified or a transition needs incompatible state changes
- **THEN** deployment stops before replacing services or initializing substitute state

#### Scenario: An update would change the installed BB version

- **WHEN** an existing installation without a verified release or a worker entering management needs a BB version change
- **THEN** deployment refuses the combined operation before changing services or settings

#### Scenario: The first adopted release is verified

- **WHEN** adoption succeeds
- **THEN** it publishes one current release with the original installation and no rollback target

### Requirement: Releases retain their verified image identities

The deployer SHALL build from reviewed pinned inputs, record exact image identities and retain the verified current release and its images until a successor passes verification and is published. Building or moving a mutable tag MUST NOT invalidate those identities. Recovery remains subject to the controller upgrade restriction.

#### Scenario: A deployment retry needs the recorded worker image

- **WHEN** a required verified worker image is missing or the expected tag resolves to another ID
- **THEN** recovery fails safely and reports the discrepancy without substituting an unverified build

#### Scenario: A build fails after changing a service tag

- **WHEN** a candidate build fails
- **THEN** running services and current selection remain unchanged and the verified images remain available by identity

### Requirement: Status distinguishes current drift from pending cleanup

`just status` SHALL report the selected current revision, service health and observable drift in images, settings, worker identity and sandbox configuration. It MUST distinguish pending cleanup from a failed deployment and leave the installation unchanged.

#### Scenario: Cleanup stopped after publication

- **WHEN** status finds verified current services and pending cleanup
- **THEN** it identifies the published revision and remaining cleanup without deleting anything or selecting another revision

#### Scenario: A live image differs from current

- **WHEN** a managed service runs an unexpected image
- **THEN** status reports drift and exits unsuccessfully without repairing it

### Requirement: Publication requires a healthy installation with accessible thread data

The deployer MUST verify controllers, policy loaders, required sign-in, applicable worker and engine connectivity, sandbox enforcement and continuity of existing thread data before publishing. The current release SHALL be the sole authority after publication.

#### Scenario: Verification fails after partial replacement

- **WHEN** a service changed and any required check fails
- **THEN** the candidate remains unpublished, the operator can identify partial changes and the original release, images and required files remain available, subject to the controller upgrade restriction

#### Scenario: Publication is interrupted

- **WHEN** deployment stops during publication
- **THEN** the selected record describes either the complete prior verified release or the complete newly verified release, with no dependency on a previous link

### Requirement: Recovery reapplies the verified current release in place

Except during an unfinished forward-only controller or bundled BB Box upgrade, `just recover` SHALL reapply current using its recorded images, policy and managed settings with live host overrides. Recovery MUST preserve persistent state and enforce the selected BB Box path, live version and image provenance for managed workers before worker or engine changes. It MUST NOT rewind data, select another release or cross installation boundaries.

#### Scenario: A newer controller may have accessed persistent data

- **WHEN** a forward BB or BB Box upgrade has entered the replacement phase but has not published, even if the controller is offline
- **THEN** recovery refuses before retagging images or starting services and preserves the original evidence
- **AND** after publication recovery targets the new current release even if cleanup is unfinished

#### Scenario: The controller is reachable with source drift

- **WHEN** the managed registration, running version or bundled source differs from current, or the running image is neither current nor a verified replacement with both pins unchanged
- **THEN** recovery refuses before changing services, tags, worker, engine or plugin state

#### Scenario: Ordinary controller replacement stopped before publication

- **WHEN** the running or stopped controller matches the exact replacement image recorded in the interrupted attempt, both pins are unchanged and all applicable identity checks pass
- **THEN** recovery may reapply the current release and its original images without publishing the replacement

#### Scenario: The controller is stopped

- **WHEN** BB cannot answer the sign-in, idle and plugin checks
- **THEN** recovery first requires the selected controller image or verified evidence of the exact replacement with unchanged BB and BB Box pins before it may prepare and restore only the verified controller and required loader
- **AND** a failed check reports preparatory changes and leaves ordinary stopped workers and engine services and tags untouched

#### Scenario: A stopped newer controller survives loss of both attempt records

- **WHEN** the stopped controller indicates a different BB version or bundled BB Box pin, or has an unverified image identity
- **THEN** recovery refuses before retagging or starting any service even if no attempt records remain

#### Scenario: The boot hook recognizes a missing AppArmor profile

- **WHEN** startup finds the exact existing worker or engine with the recognized missing-profile error
- **THEN** it may retry only that container once after loader readiness, preserving home checks and prohibiting replacement or unrelated starts

#### Scenario: A first installation fails before publication

- **WHEN** there is no verified current release
- **THEN** recovery reports that fact and preserves setup records and data
- **AND** retry of the same commit can resume successful setup only with matching setup identity and image

#### Scenario: First engine activation stops before publication

- **GIVEN** current includes neither engine service and the pending activation matches the live configuration and resources
- **WHEN** recovery follows an interrupted activation, including after creation of the engine
- **THEN** it restores and verifies only the recorded current services and applicable worker with their original images and continuity checks
- **AND** the deployer reports activation as pending, preserves its inputs, TLS, bridge and volume and neither disables the engine nor selects, retags, starts or replaces pending services
- **AND** the independent boot hook retains only its existing missing-profile retry for the exact container
- **AND** it leaves current unchanged and retains the original comparison until activation verifies and publishes

#### Scenario: Deployment resumes the first engine activation

- **WHEN** the same reviewed candidate is retried with matching activation evidence, settings, policy, image identities and existing resources
- **THEN** deployment resumes under the usual guards with the original TLS identities and any already-created engine volume
- **AND** it publishes both engine service identities only after all checks including rootless access from the worker over mutual TLS and thread continuity pass, even at the same revision

#### Scenario: Engine activation cannot be identified safely

- **WHEN** an existing engine lacks configuration, pending resources lack matching activation evidence, a recorded volume is missing, or ownership, settings or identities conflict
- **THEN** the operation refuses the unsafe transition for operator review without substituting images, credentials or storage
- **AND** once current includes the engine, recovery requires the full recorded service set and rejects removal of engine configuration

### Requirement: Cleanup retires only obsolete deployment resources

After verified publication the deployer SHALL automatically remove obsolete owned host tags, allowing Docker to reclaim unreferenced images, and remove obsolete owned receipts, release files and scratch. Cleanup MUST preserve selected and in-use resources, persistent state, backups, shared caches, unrelated host resources and all development engine contents.

#### Scenario: A successful update supersedes a worker image

- **WHEN** the new worker and thread data have passed verification and the new release is current
- **THEN** cleanup retires the unreferenced old worker tag and corresponding receipt together so future builds can reuse those inputs

#### Scenario: An older release is still referenced

- **WHEN** a running or stopped container, an active bind source, a shared tag or a pending recovery still needs an asset
- **THEN** cleanup protects that dependency and reports the reason
- **AND** unknown ownership or changed tag identity never authorizes deletion

#### Scenario: Cleanup can establish only partial ownership

- **WHEN** the deployer can verify an obsolete owned tag and its recorded image identity
- **THEN** it removes only that eligible tag without force or parent pruning
- **AND** it never targets bare image IDs, unrelated aliases or unverified build results

#### Scenario: Removal stops between a worker tag and its receipt

- **WHEN** the verified obsolete tag was removed but the old receipt remains
- **THEN** the next mutating operation reconciles the receipt against remaining references before using those worker inputs
- **AND** recovery still rejects an unavailable required current image

#### Scenario: An attempt leaves temporary files or cleanup fails

- **WHEN** a later deploy or recover finds abandoned deployment scratch or unfinished cleanup
- **THEN** it rechecks ownership and references, retries safe cleanup and reports any remaining failures
- **AND** cleanup alone never triggers a build, restart, publication or reversal of a successful deployment

### Requirement: Reviewed controller upgrades proceed in place

The exact stable `bb-app` dependency in the reviewed commit’s `controller/package.json` SHALL determine the deployment target. On an otherwise matching installation with a verified current release, the deployer SHALL accept a higher numeric major.minor.patch version without a separate list of version pairs. It MUST check the running controller against its release and preserve persistent state. Once replacement could start a newer controller, the upgrade MUST proceed forward only.

#### Scenario: The reviewed version increases

- **WHEN** the running version and image match current and only the controller needs replacement
- **THEN** plan reports both versions and the replacement without mutation
- **AND** deployment checks identity and idleness again after build, replaces only BB on the same data bind and verifies the target image and version before publication
- **AND** the same managed worker reconnects with its enrollment and home, existing thread and file checks pass and unrelated services remain running
- **AND** after publication the old owned controller version and protection tags are retired when safe, preserving moved tags, shared images and references including stopped setup containers
- **AND** a repeat leaves services unchanged

#### Scenario: The transition is unsafe

- **WHEN** the live version or image drifts, the pins are invalid, the candidate requests a downgrade, or the upgrade requires other service or worker changes
- **THEN** plan and deploy refuse before building or changing services

#### Scenario: An upgrade fails before replacement is authorized

- **WHEN** preparation fails before the upgrade enters the forward-only phase
- **THEN** current remains selected and ordinary current-release recovery remains available

#### Scenario: The upgrade is interrupted before publication

- **WHEN** the replacement phase began and the same reviewed deployment is retried with matching evidence and storage
- **THEN** it uses the original observations and exact prepared image, replacing the still-running verified old controller or verifying the running candidate in place
- **AND** plan and status distinguish this pending upgrade from completed publication with cleanup outstanding
- **AND** any failed continuity check keeps the prior selection and protects both images

#### Scenario: Forward retry cannot be verified

- **WHEN** the candidate differs, required evidence is missing or inconsistent, the engine volume differs from the original observation even on an older manifest, or the controller is unavailable or has an unexpected identity
- **THEN** deployment stops for owner review without substituting an image, resetting the comparison or changing services

### Requirement: Reviewed BB Box upgrades proceed in place

A reviewed increase of the bundled BB Box stable version SHALL be a forward-only controller upgrade with unchanged BB. The release MUST record the bundled source pin and exact images. A managed upgrade MUST preserve the existing path registration, installation, box, enrollment and mounted home through the corresponding worker rebuild.

#### Scenario: Preview compares the installed and proposed releases

- **WHEN** the installed controller, managed plugin and worker match current and the candidate advances only BB Box and its corresponding images
- **THEN** plan shows both BB Box versions and revisions, controller replacement and the guarded worker rebuild without changing state
- **AND** status compares the installation with current independently of the candidate

#### Scenario: Upgrade is ineligible

- **WHEN** current lacks a verifiable bundled source, the live installation has drifted, the pin is invalid, the same version changes source, the version decreases or the upgrade includes a BB version change or unrelated service changes
- **THEN** plan and deploy explain the refusal before building or changing the installation

#### Scenario: The controller has no managed worker

- **WHEN** the reviewed bundled pin advances on a controller-only release without a BB Box registration or worker
- **THEN** deployment verifies and records the new bundled pin without registering BB Box or creating a worker

#### Scenario: First adoption would coincide with an upgrade

- **WHEN** a bundled pin change encounters an unmanaged BB Box registration or worker, even with worker opt-in
- **THEN** plan and deploy refuse the pin change before build or mutation

#### Scenario: Both images change under the same BB version

- **WHEN** deployment prepares the controller and managed worker images
- **THEN** it protects current images through tag reuse, rechecks identity and idle state, and records original continuity evidence before allowing replacement
- **AND** it verifies the new controller image, registered path and running BB Box before worker changes
- **AND** the only permitted BB Box configuration edit is the revision-checked change of `linux-image` to the verified candidate worker tag
- **AND** it uses BB Box to rebuild the existing worker under the usual ownership, idle and sandbox checks
- **AND** publication and cleanup require verified reconnection, thread and file continuity and applicable engine access over mutual TLS
- **AND** repeating the deployment leaves the installation unchanged

#### Scenario: Deployment stops between replacements

- **WHEN** the candidate controller could have accessed the data bind but publication has not completed
- **THEN** plan and status identify the pending upgrade and recovery cannot start the prior controller even at the same BB version
- **AND** only the same reviewed candidate with the original evidence and exact prepared images may resume
- **AND** retry verifies completed work and continues from the original or already rebuilt worker without repeating a successful rebuild or resetting data checks
- **AND** missing or conflicting evidence, an unavailable controller or uncertain worker identity stops deployment for owner review with both sets of images retained

#### Scenario: Configuration was saved before interruption

- **GIVEN** the verified candidate controller, the original enrolled worker and the saved candidate worker tag
- **WHEN** the same deployment resumes with matching evidence
- **THEN** it proceeds to the guarded rebuild without rewriting configuration
- **AND** an unexpected tag, resize or other managed drift blocks further changes
