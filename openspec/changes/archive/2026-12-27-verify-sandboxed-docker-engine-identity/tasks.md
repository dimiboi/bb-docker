# Tasks

## 1. Verify the daemon reached through Claude's relay

- [x] 1.1 In `vm/check_claude.py`, read the daemon ID from the local Unix socket inside `bb-engine` on each run. Stage the reference beside the probe under existing cleanup. Extend the `ClaudeVMTests.execute` mock in `tests/test_vm.py` to return a distinct synthetic ID for the engine-local query. Verify the query target and staged value in both full and ordinary-only runs. Confirm a failed query or blank ID prevents the Claude turn.
- [x] 1.2 In `vm/fixtures/claude_probe.py`, read the reference and query the ID and rootless security option together through the ordinary turn's unmodified Docker launcher. Test that matching nonempty IDs and rootless mode pass without a context override, and that changing only the observed ID fails.
- [x] 1.3 Cover the sandbox comparison in `tests/test_claude_vm.py`, including a mismatched ID, missing or malformed results and a matching ID without the exact rootless security option. Retain coverage for TLS failure, private diagnostics and the absence of Docker calls during Goal and resume phases. Run both modules with `python3 -m unittest discover -s tests -p 'test*vm.py'`.
- [x] 1.4 Update `docs/development-engine.md` to explain the saved and relayed contexts and show how the operator passes a one-use fingerprint from the engine socket into the sandbox example. Verify with stubbed commands that a failed query, blank ID, missing or blank reference, mismatch or missing rootless mode stops the example before `mktemp`, the cleanup trap and all Compose calls. Confirm a verified relay reporting `default` can proceed.

## 2. Check integration

- [x] 2.1 Run `just test`, `git diff --check` and `openspec validate --all --strict --no-interactive`. Confirm the full suite still invokes the ordinary Claude check before and after worker replacement and retains independent mutual TLS coverage, including rejection without a client certificate. Leave both VM suites to GitHub Actions.
