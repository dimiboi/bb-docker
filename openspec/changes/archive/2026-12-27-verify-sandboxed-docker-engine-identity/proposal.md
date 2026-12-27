# Proposal

## Why

Claude's Docker relay sets a temporary loopback endpoint, so `docker context show` can report `default` even when Claude reaches the intended development engine. The guide rejects that working connection, while the existing VM probe would accept any reachable rootless daemon.

## What Changes

- Correct the context guidance and the precondition in the Compose example in `docs/development-engine.md`. Explain the difference between the worker's saved `dev-engine` context and the context Docker reports through Claude's relay.
- Extend the existing Claude VM check to compare the daemon ID returned inside the sandbox with a reference read directly from the engine's own Unix socket. Require rootless mode and keep the existing mutual TLS checks independent of this comparison.
- Add a negative test in `tests/test_claude_vm.py` where Docker succeeds and reports rootless mode but returns a different daemon ID.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `vm-verification` must verify which rootless daemon Claude reaches through the sandbox relay.

## Impact

Limit changes to the guide, the existing VM harness and Claude probe, and their tests. The engine health check already uses the local socket inside `bb-engine`. The existing `security-isolation` requirements remain in force. No new scripts, configuration options, production dependencies, launcher changes, worker rebuild or migration are needed.
