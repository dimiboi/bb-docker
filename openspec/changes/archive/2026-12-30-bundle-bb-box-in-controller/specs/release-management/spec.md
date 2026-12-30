# Spec Delta

## ADDED Requirements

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

## MODIFIED Requirements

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
