# Release Management Delta

## ADDED Requirements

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
