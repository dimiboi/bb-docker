# Spec Delta

## MODIFIED Requirements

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
