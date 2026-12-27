# VM Verification Specification

## Purpose

Define the intended coverage and limits of the fast and full deployment suites in a Debian guest.

## Requirements

### Requirement: Clean runs isolate the deployment target

Each clean suite SHALL use dedicated guests, each with its own kernel, Docker daemon and AppArmor policy store. It SHALL ignore deployment host settings, use no shared directories or forwarded SSH agent and require no production credentials. Guests have outbound network access, so operators MUST use trusted inputs.

#### Scenario: Local changes exist at suite start

- **WHEN** a local suite selects the deployment under test
- **THEN** it uses the committed HEAD archive for deployment and the local checkout for the driver and guest setup
- **AND** upgrade and failure fixtures leave the operator's branch untouched

#### Scenario: Guest retention depends on the run

- **WHEN** a clean suite exits normally with success or failure
- **THEN** it deletes its disposable guests, although forced interruption can leave a guest behind
- **AND** the separate persistent inspection guest uses the fast fixture and retains state across stops

### Requirement: Both suites exercise deployment and cold boot

Both suites SHALL check required sign-in, worker connectivity, enforced AppArmor, active seccomp, absence of the guest Docker socket in the worker and synthetic credential hiding. They SHALL check rootless engine access, rejection without a client certificate, Compose service communication and isolation of the application from the controller.

#### Scenario: Work is queued before upgrade

- **WHEN** a scheduled thread blocks an upgrade
- **THEN** each suite checks that containers and the current release remain unchanged before removing the thread and retrying

#### Scenario: Deployment repeats or a build fails

- **WHEN** the same deployment is applied again
- **THEN** each suite checks that running container identities remain stable
- **AND** a subsequent deliberate build failure must leave the successful release selected

#### Scenario: Guest starts after shutdown

- **WHEN** the guest cold boots
- **THEN** each suite checks the same containers return, the worker reconnects, controller and development volume markers survive and worker and application probes still succeed

### Requirement: Fast coverage includes interrupted legacy migration

The fast suite SHALL exercise controller replacement, stopped-controller recovery, rollback and cold boot with a reduced worker and a compatible plugin. The ordinary lifecycle guest uses a mounted worker home volume. Only the separate legacy migration guest starts with an unmanaged worker whose home is in its writable layer. Neither guest establishes an upgrade from an incompatible plugin or a full worker image build.

#### Scenario: Adoption encounters a legacy home

- **WHEN** management is enabled and migration is interrupted after verified copy and again after replacement connects
- **THEN** the suite checks that ordinary deployment refuses both the legacy home and pending migration
- **AND** retries must preserve the receipt, machine identity, files and engine access

#### Scenario: Migrated worker is stopped

- **WHEN** recovery starts the migrated worker
- **THEN** the suite checks the same machine identity and data return

### Requirement: Full coverage includes managed replacement and restore

The full suite SHALL start with a fresh managed Ubuntu worker, check replacement on image change and exercise recovery and rollback independently after controller drift and a failed worker build.

#### Scenario: Worker image changes

- **WHEN** the changed image replaces the worker container
- **THEN** the suite checks continuity of the box, machine and home

#### Scenario: An excluded cache marker exists before manual backup

- **GIVEN** the suite writes an excluded cache marker before taking the manual backup
- **WHEN** the suite restores that backup after deploying a changed release
- **THEN** it checks the narrowed home exclusions and omitted image archives, restored release, controller health, machine identity and files
- **AND** the marker must contain the same bytes after restore and the pre-restore snapshot must survive
- **AND** the VM leaves the marker unchanged between backup and restore. The separate offline check in `tests/test_backup.py` covers preservation of live content changed after backup.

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
