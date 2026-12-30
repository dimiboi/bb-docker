# Controller Convergence Specification

## Purpose

Define which shared BB settings a managed deployment reconciles and what operators can observe when those settings change.

## Requirements

### Requirement: Managed settings converge through supported BB interfaces

Deployment SHALL read live settings through the BB CLI and apply only differences through supported commands. It MUST NOT edit the BB database directly. A conflicting BB Box configuration revision MUST stop deployment. For other settings, operators SHOULD avoid concurrent edits during comparison and application.

#### Scenario: BB Box configuration changed concurrently

- **WHEN** BB Box reports a configuration revision conflict
- **THEN** deployment stops and the operator reviews a fresh plan before retrying

#### Scenario: Repeated deployment

- **WHEN** the managed settings already match
- **THEN** deployment issues no setting changes

### Requirement: Shared settings apply across enrolled machines

Deployment SHALL configure the declared server-wide machine address and idle provider session timeout, verify the pinned version for the controller being inspected and require Browser Automation to be running. During an upgrade the old controller MUST only be inspected. Settings writes MUST require the candidate controller running its exact target version.

#### Scenario: Another machine joins the deployment

- **WHEN** the operator prepares to adopt the shared machine address
- **THEN** the operator MUST confirm every enrolled machine can reach it
- **AND** the idle timeout applies to provider sessions across all machines

#### Scenario: Upgrade preview inspects the installed controller

- **WHEN** the candidate declares a reviewed newer version and the live controller matches current
- **THEN** plan and pre-replacement checks can compare settings without applying them to the old controller

#### Scenario: The replacement reports an unexpected version

- **WHEN** the new controller responds but its version differs from the candidate pin
- **THEN** deployment refuses settings writes and publication, retaining the upgrade evidence for review

### Requirement: Managed instructions preserve personal text

The controller SHALL maintain its marked instructions block in the controller's AGENTS.md and preserve text outside that block.

#### Scenario: Personal instructions surround the managed block

- **WHEN** the controller refreshes the managed instructions
- **THEN** personal text before and after the block remains unchanged

### Requirement: Claude launcher adoption respects masked values

Deployment SHALL seed the declared Claude launcher and verify its machine environment row and management note. BB masks the value, so status MUST limit its assessment to the visible row and note.

#### Scenario: An existing row lacks the management marker

- **WHEN** deployment encounters an unmarked launcher row
- **THEN** adoption stops until the operator privately reviews the row and explicitly sets the intended non-secret value and note through BB

#### Scenario: Only the masked value changes

- **WHEN** the launcher value changes while its management note remains intact
- **THEN** status cannot detect the change

### Requirement: Managed worker concurrency matches the global limit

Deployment SHALL set the declared global limit and the same explicit limit on the managed worker using the machine ID from BB Box enrollment. Status SHALL verify the global limit, managed override and effective worker limit.

#### Scenario: The managed worker has fewer processors than turn slots

- **WHEN** the global limit is four and the worker has an automatic limit of two
- **THEN** deployment sets the worker override to four after enrollment
- **AND** a repeated deployment with both limits at four makes no concurrency writes

#### Scenario: Another host has an override

- **WHEN** another machine has a concurrency override
- **THEN** plan and status SHALL ignore that override
- **AND** deployment SHALL preserve it even when correcting the managed worker's limit

### Requirement: Deployment manages only required plugins

The deployer SHALL preserve user control of optional plugins through BB's normal interfaces. It MUST continue to require Browser Automation and, for managed workers, the reviewed BB Box supplied by the controller image.

#### Scenario: The owner changes an optional plugin

- **WHEN** the owner installs, updates, disables or removes an optional plugin such as BB Sidebar
- **THEN** that difference alone produces no drift in status, planned changes or deployment writes
- **AND** controller replacement reuses the same persistent registry, plugin files and settings without reverting the owner's choice

#### Scenario: BB Box is managed by the release

- **WHEN** the managed installation is healthy
- **THEN** BB offers no independent plugin update for the registered BB Box path
- **AND** a disabled, missing or substituted managed plugin is reported as drift and cannot pass verification

### Requirement: BB can regenerate bundles without replacing the reviewed source

The controller SHALL provide its runtime user read-only access to the bundled source and dependencies and temporary write access to generated bundles at `/opt/bb-box/dist`. The BB home MUST remain on the persistent data bind.

#### Scenario: The controller starts with empty generated output

- **WHEN** the controller starts or restarts with an empty temporary bundle directory
- **THEN** BB can regenerate frontend and host bundles and run the selected plugin without fetching plugin source or dependencies at runtime

#### Scenario: A mount hides plugin inputs

- **WHEN** a mount masks or substitutes the image's source or dependencies, or the required temporary output mount is absent or unusable
- **THEN** deployment reports the problem and refuses to accept the controller as healthy
