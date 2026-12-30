# Spec Delta

## ADDED Requirements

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
