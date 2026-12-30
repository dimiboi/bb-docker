# Spec Delta

## MODIFIED Requirements

### Requirement: Managed BB Box and worker builds share upstream provenance

A managed release SHALL pin the controller's BB Box plugin and worker setup to one version, full commit from `https://github.com/ahkohd/bb-box.git` and archive SHA-256. Both builds MUST verify the archive before extraction and identify the source in the images. Managed checks MUST verify the exact registered path `path:/opt/bb-box`, running version and controller image provenance against the release being inspected.

#### Scenario: Existing upstream installation matches

- **GIVEN** an existing worker uses a running plugin with the verified path, live version and image provenance
- **WHEN** the operator previews and deploys a release using that pin
- **THEN** deployment reuses the installed plugin without removing, reinstalling or repinning it
- **AND** on first opt-in, a different worker image requires a reported difference and refusal before live changes
- **AND** after verified management, a worker image change follows the ordinary guarded rebuild path and preserves the installation, box, machine and home

#### Scenario: Source identity is incomplete or inconsistent

- **WHEN** an installed plugin has an ambiguous identity, an unexpected source, a mismatched running version or unverified image provenance
- **THEN** managed preview and deployment reject the mismatch before changing the plugin or worker
- **AND** matching a version string or commit alone cannot authorize a different source

#### Scenario: Worker source archive differs from the reviewed digest

- **WHEN** the downloaded setup archive fails checksum verification
- **THEN** the build stops before extracting sources or building an image
- **AND** the running worker and current release remain unchanged

#### Scenario: Controller plugin archive differs from the reviewed digest

- **WHEN** the downloaded plugin archive fails checksum verification
- **THEN** the controller build stops before extraction or dependency installation
- **AND** the running installation and current release remain unchanged

#### Scenario: Registration metadata lags a successful upgrade

- **WHEN** the stored version is older but the path, running version, image identity and source match the selected release
- **THEN** deployment accepts the effective version and leaves the registration intact
- **AND** an old or unavailable running version after startup cannot pass on the strength of registration metadata alone

### Requirement: Worker management preserves the enrolled installation

Deployment SHALL manage a fresh worker by default and leave an existing installation unmanaged until explicit opt-in. After the first successful managed release, deployment MUST refuse to abandon the worker.

#### Scenario: Fresh installation uses the default

- **WHEN** a fresh deployment proceeds without an opt-out
- **THEN** deployment registers the bundled path once, configures BB Box and verifies the running plugin before creating an unprivileged worker with its own home volume

#### Scenario: Controller-only installation

- **WHEN** the operator opts out before first deployment
- **THEN** deployment sets up the controller without registering BB Box or managing a worker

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

- **WHEN** an existing installation has a Git registration, a different path or missing evidence of the managed registration
- **THEN** managed deployment refuses to install, remove or switch the plugin and preserves the installed plugin and its records
- **AND** an unmanaged installation stays unmanaged and a previously managed worker cannot be abandoned to bypass the check

#### Scenario: A later release attempts to abandon an enrolled worker

- **WHEN** deployment or recovery would replace the managed installation with another box, home or enrollment or disable worker management
- **THEN** it refuses the transition and preserves existing state
