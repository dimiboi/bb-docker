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
