# Release Management Specification

## Purpose

Define how operators preview, apply and recover reviewed SSH releases while preserving installed state. Manual Compose lacks this release coordination, drift reporting and guarded recovery.

## Requirements

### Requirement: Managed releases use a clean committed candidate

Operators SHALL make deployment changes in the repository first. Plan and deploy SHALL use the clean, committed `HEAD` as the candidate. Private settings, credentials and runtime state MUST stay outside the release. Deployment SHALL apply only required changes.

#### Scenario: An operator previews a reviewed commit

- **WHEN** the operator runs `just plan` from a clean checkout
- **THEN** the plan reports candidate changes without building images, restarting services, creating a backup or changing release pointers

#### Scenario: A reviewed candidate changes a service

- **WHEN** the operator deploys the clean commit after reviewing its plan
- **THEN** deployment uses that commit's archive and applies the affected services

#### Scenario: The deployed revision already matches

- **WHEN** the same revision is deployed again and the managed state matches
- **THEN** deployment makes no changes and creates no backup

### Requirement: Adoption preserves the existing installation

Before adopting a healthy installation, the operator MUST make a consistent backup and verify that the private deployment root uses the existing controller data mount and any enabled engine's live TLS material and data volume. Adoption SHALL preserve service project and bridge identities, required sign-in and worker identity.

#### Scenario: Adoption plan reveals differences

- **WHEN** the operator prepares the first deployment of an existing installation
- **THEN** the operator MUST carry over applicable host overrides and resolve planned differences in mounts, profiles, firewall rules and settings before applying

#### Scenario: The deployment root cannot use the existing state paths

- **WHEN** the live mounts or deployment root ownership cannot meet the adoption prerequisites
- **THEN** the operator MUST arrange a separate migration before adoption

#### Scenario: The first adopted release is verified

- **WHEN** the first managed SSH deployment of an existing installation succeeds
- **THEN** it establishes the current release with no previous release
- **AND** the operator keeps the original deployment copy until the adoption is verified

### Requirement: Deployment requires a verified pre-deploy backup and successful checks

Deployment MUST complete a verified pre-deploy backup before applying candidate changes. Capture may briefly stop and restart the existing services unchanged. Deployment SHALL advance release pointers only after checking service health, required sign-in, policy loaders and controller reachability from any existing worker. When the development engine is enabled, verification SHALL also check worker access to it.

#### Scenario: The pre-deploy backup fails

- **WHEN** the backup cannot complete successfully
- **THEN** deployment stops before applying the candidate

#### Scenario: Applying or verifying a candidate fails

- **WHEN** a service has changed but apply or verification fails
- **THEN** the release pointers remain unchanged and live services may need recovery

### Requirement: Status exposes drift from the verified release

`just status` SHALL report the current and previous revisions, service health and observable differences between the live state and the deployed release, including running images, managed settings, worker identity and sandbox configuration. Status MUST NOT create a backup.

#### Scenario: An interruption leaves the previous pointer out of sync

- **WHEN** the previous pointer disagrees with the rollback target recorded by the current verified release
- **THEN** status reports drift and exits unsuccessfully
- **AND** plan reports the mismatch without changing it

### Requirement: Releases retain their verified image identities

Release builds SHALL use the reviewed, pinned inputs. Live package repositories can yield different worker images from the same commit. Operators MUST retain the images and release metadata needed for current release recovery and previous release rollback. Successful image creation alone MUST NOT mark a release verified.

#### Scenario: A deployment retry needs the recorded worker image

- **WHEN** the recorded worker image is missing or its tag points to another image
- **THEN** the operation stops until the recorded image is recovered

### Requirement: Recovery and rollback preserve persistent data

`just recover` SHALL reapply the current verified release. `just rollback` SHALL reapply the previous successful release using retained images and current host overrides. Both SHALL leave persistent controller data, worker homes, TLS and application volumes in place. The operator MUST check data compatibility before rolling back software and arrange an explicit migration for AppArmor, development engine policy or engine topology changes.

#### Scenario: The controller is stopped

- **WHEN** recovery cannot use the stopped controller to check sign-in and queued work
- **THEN** it restores the verified controller image and required loader before performing those checks

#### Scenario: Rollback selects a predecessor

- **WHEN** the operator requests rollback
- **THEN** the current manifest determines the target, falling back to the previous link for older manifests without a predecessor field
- **AND** rollback reconciles the target release's managed settings subject to the worker adoption boundary

#### Scenario: The current release exists after an interrupted deployment

- **WHEN** the operator recovers the current release
- **THEN** recovery verifies that release and reconciles any drift in its previous pointer

#### Scenario: A first installation fails before a release is verified

- **WHEN** there is no verified release to recover
- **THEN** the operator preserves the setup container and data, resolves the failure and retries the same commit
- **AND** successful setup can resume when its private record matches the commit and completed setup image

### Requirement: Managed recovery and rollback respect the selected plugin pin

Recovery and rollback MUST verify the installed BB Box source against the selected managed release before applying worker or development engine changes. If BB is offline, the deployer SHALL limit preparatory changes to the verified controller and its required loader until sign-in, idle work and source checks pass. Refusal MUST preserve plugin state and release pointers.

#### Scenario: The installed source has drifted from the current release

- **GIVEN** the reachable controller reports a source different from the current release's pin
- **WHEN** the operator requests recovery after an interrupted deployment
- **THEN** recovery refuses the incompatible source before changing the worker, engine or their image tags
- **AND** it leaves the installed plugin and original release selection intact

#### Scenario: Rollback selects an incompatible predecessor

- **GIVEN** the current release and installed plugin agree on a pin and the predecessor declares a different pin
- **WHEN** the operator requests rollback with BB reachable
- **THEN** rollback refuses the predecessor without changing services, image tags, plugin state or release pointers

#### Scenario: A stopped controller prevents the initial source check

- **GIVEN** the controller and a normally stopped managed worker are offline
- **WHEN** recovery or rollback brings up the required loader and controller and discovers an incompatible plugin
- **THEN** the deployer reports the refusal and any controller or loader changes
- **AND** the worker stays stopped, engine and engine-policy tags and services are unchanged, and neither release pointer moves

#### Scenario: The controller boot hook recognizes a missing profile

- **WHEN** the controller starts before BB can report the source and an identified worker or engine exited with the recognized missing-AppArmor-profile error
- **THEN** the existing boot hook may retry only that exact container once its loader is ready
- **AND** this exception MUST NOT authorize other starts, replacement, engine retagging or bypassing the source check
