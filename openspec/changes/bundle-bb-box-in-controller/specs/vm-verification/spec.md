# Spec Delta

## ADDED Requirements

### Requirement: Local build cache reuse preserves clean guest isolation

Local suites MAY clone an explicitly prepared, stopped Lima base containing only provisioning and build cache from a trusted commit. Preparation SHALL use the template, scripts and build inputs from that commit. Each clone SHALL be writable and independent and SHALL pass the same deployment and lifecycle checks as a fresh guest. Reuse MUST preserve the existing guest marker, loopback SSH and mount isolation checks. The base MUST contain no deployed BB state, credentials, worker enrollment or unrelated workloads and MUST remain unchanged during suite runs.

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

## MODIFIED Requirements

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
