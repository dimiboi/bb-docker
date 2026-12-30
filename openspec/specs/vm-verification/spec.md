# VM Verification Specification

## Purpose

Define the intended coverage and limits of the fast and full deployment suites in a Debian guest.

## Requirements

### Requirement: Clean runs isolate the deployment target

Each clean suite SHALL use one dedicated guest with its own kernel, Docker daemon and AppArmor policy store. It SHALL ignore deployment host settings, use no shared directories or forwarded SSH agent and require no production credentials. Guests have outbound network access, so operators MUST use trusted inputs.

#### Scenario: Local changes exist at suite start

- **WHEN** a local suite selects the deployment under test
- **THEN** it uses the committed HEAD archive for deployment and the local checkout for the driver and guest setup
- **AND** upgrade and failure fixtures leave the operator's branch untouched

#### Scenario: Guest retention depends on the run

- **WHEN** a clean suite exits normally with success or failure
- **THEN** it deletes its disposable guest, although forced interruption can leave a guest behind
- **AND** the separate persistent inspection guest uses the fast fixture and retains state across stops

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

### Requirement: Full worker checks distinguish sandbox evidence from connectivity

The full suite SHALL check installed tools, skills and policies and exercise Codex and Claude Code with temporary homes, synthetic credentials and a deterministic Claude request. Neither suite establishes authenticated provider turns, model inference, BB Connect behavior or host OS upgrade compatibility.

#### Scenario: Provider commands read test files

- **WHEN** the commands attempt to read a control and a protected synthetic credential
- **THEN** the control must be readable and the credential inaccessible

#### Scenario: Two browser launch paths are exercised

- **WHEN** the suite checks standalone Chrome and a local headless Browser Automation session
- **THEN** standalone Chrome must run JavaScript with renderer sandboxing
- **AND** the plugin check covers opening, taking a synthetic page snapshot and closing the session without establishing renderer sandboxing for that session

### Requirement: Claude reaches the intended rootless development engine

The full VM suite SHALL compare the daemon ID observed through Claude's sandboxed Docker client with a reference obtained directly from the development engine, independently of the worker and relay. Both IDs MUST be nonempty and equal. The suite SHALL also require rootless mode and retain independent mutual TLS checks. The displayed context name alone SHALL determine neither success nor failure.

#### Scenario: Claude uses the loopback relay

- **WHEN** Docker reports `default` through the relay, both daemon IDs match, and the rootless and mutual TLS checks pass
- **THEN** the engine check SHALL pass without forcing a context override

#### Scenario: A different rootless daemon responds

- **WHEN** Claude's Docker query succeeds and reports rootless mode but the daemon ID differs from the engine's reference ID
- **THEN** the engine check SHALL fail even if the connection passes certificate verification

#### Scenario: Identity cannot be established

- **WHEN** either query fails or returns an empty daemon ID
- **THEN** the engine check SHALL fail regardless of the displayed context

#### Scenario: Matching IDs cannot establish transport security or rootless mode

- **WHEN** the IDs match but rootless mode or mutual TLS verification fails
- **THEN** the suite SHALL fail

### Requirement: Both suites verify the upstream BB Box source

Each VM suite SHALL verify the registered image path, running plugin version, temporary bundle mount and controller image provenance against the reviewed upstream pin on deployment and after cold boot. Neither suite establishes an in-place upgrade from an incompatible plugin.

#### Scenario: A different source provides a working box

- **WHEN** BB Box responds but the registration, effective version or image revision differs from the expected pin
- **THEN** verification fails even if the worker connects

#### Scenario: Fast fixture follows the bundled source

- **WHEN** the fast guest prepares its reduced worker
- **THEN** it uses the pinned startup scripts from the controller image and exercises path registration without depending on a Git plugin cache

#### Scenario: Full guest checks fresh installation at the target pin

- **WHEN** the full suite deploys the reviewed target on empty controller and worker storage
- **THEN** it verifies fresh path registration, enrollment, the worker's own mounted home and provider availability
- **AND** the separate upgrade fixture cannot reuse that registration, enrollment or seeded home

#### Scenario: Full guest upgrades BB Box through the controller image

- **GIVEN** a managed path registration, an optional user plugin and the existing thread, upload and worker file fixtures
- **WHEN** a reviewed BB Box upgrade replaces the controller and rebuilds the managed worker with the same BB version
- **THEN** the suite proves the new server, frontend and host bundles are effective and BB offers no independent BB Box update
- **AND** it verifies the original installation, box, enrollment, home, sandbox enforcement, thread data and rootless engine over mutual TLS
- **AND** the optional plugin still works, ordinary restart regenerates working bundles and repeat deployment requires no changes

### Requirement: Full coverage proves managed replacement and current recovery

The full suite SHALL begin with a fresh managed Ubuntu worker and verify provenance, recovery of stopped services, worker replacement, access to existing work and safe cleanup. It MUST exercise failed preparation and partial application separately from successful publication.

#### Scenario: Fresh managed installation uses a consistent revision

- **WHEN** the full suite deploys the pinned upstream plugin and worker
- **THEN** the worker image identifies the reviewed origin and the same commit as the plugin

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

### Requirement: Local build cache reuse preserves clean guest isolation

Local suites MAY clone a stopped Lima base explicitly prepared with a trusted commit's template, scripts and build inputs. The base MUST hold only provisioning and build cache and remain unchanged during suites. Each clone SHALL be writable and independent, preserve the guest marker, loopback SSH and mount isolation, and pass the same deployment and lifecycle checks as a fresh guest. The base MUST contain no deployed BB state, credentials, worker enrollment or unrelated workloads.

#### Scenario: The local build cache is ready

- **WHEN** the prepared base matches the build inputs and a local suite allows reuse
- **THEN** it clones the stopped base into a new disposable guest and removes only that guest after the suite
- **AND** the deployment still builds and verifies its own images and state

#### Scenario: A fresh guest is needed

- **WHEN** the cache is missing or stale, the operator requests a cold run or the suite runs in GitHub Actions
- **THEN** the suite starts a fresh guest from the normal template without requiring a cache or changing suite coverage

#### Scenario: The clone command fails

- **WHEN** cloning fails during a local suite
- **THEN** the suite starts a fresh guest if the destination is absent or the verified independent partial clone can be removed safely
- **AND** the suite stops for inspection if the partial destination cannot be verified or removed
