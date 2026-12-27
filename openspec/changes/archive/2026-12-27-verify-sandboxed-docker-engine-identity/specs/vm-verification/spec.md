# Spec Delta

## ADDED Requirements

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
