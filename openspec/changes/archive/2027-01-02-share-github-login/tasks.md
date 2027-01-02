# Tasks

## 1. Controller GitHub CLI and login mirror

- [x] 1.1 Add `controller/install-gh.sh` (pinned gh 2.106.1 with per-architecture SHA-256, invoked from `Dockerfile`) and `controller/write-gh-hosts` (stdin to a private temporary file, atomic rename), with the `.dockerignore` entries. Add `tests/controller-image.sh` (run in the Validate workflow against the built controller image) and `tests/test_controller_gh.py`. Verify with `just test` and `just lint`.
- [x] 1.2 Add `scripts/github_login.py` with the worker login read, the byte-for-byte mirror, the plugin reload and the reported states, and bundle it in `scripts/deploy.py`. Hook it into `scripts/host.py` for `plan`, `deploy` and `status`, on the no-service-change path and after the controller is running. Test state transitions, non-mutating `plan` and `status`, no-op repeat, timeout to `unknown` and that no token reaches arguments or output. Verify with `just test`.
- [x] 1.3 Record the `gh` pin in `docs/third-party.md` and document the controller login in `docs/agents.md`, `docs/operations.md` and `docs/security.md`.

## 2. Claude's sandbox uses the worker's login

- [x] 2.1 In `security/claude-policy/candidate.json` remove the credential mask rule and `Read(~/.config/gh/hosts.yml)`, and add `github.com` to `sandbox.network.allowedDomains`. Update the policy assertions in `tests/test_claude_vm.py`. Verify with `just test`.
- [x] 2.2 Update `docs/security.md`, `docs/agents.md` and `docs/development-engine.md` so that they state the new exposure and no longer describe masking.

## 3. VM verification

- [x] 3.1 Extend the Claude checks in the full suite (`vm/check_claude.py`, `vm/fixtures/claude_responder.py`) so that a sandboxed command proves digests, `git ls-remote`, the push dry run and `gh repo view` discovery, with synthetic credentials only. Cover ordering, synthetic-only use and cleanup offline in `tests/test_vm.py`.
- [x] 3.2 Add the controller checks to the full suite: login digest, `gh --version`, plugin status, and the login file unchanged after recovery and cold boot. Document them in `docs/vm.md`.

## 4. Gates

- [ ] 4.1 Run `just test`, `just lint`, `git diff --check origin/main..HEAD` and `openspec validate --all --strict`, and let CI run the Validate, `e2e` and `e2e-full` checks. The local gates passed and CI passed on `7ba9d83`. CI on the final pushed commit is still pending, so this stays open until it passes.

## Verification evidence

A manual test in a disposable Lima guest used real Claude Code 2.1.353 on a deployed worker with a synthetic token. With main's policy, the sandbox blocked `github.com` and `gh` and the Git helper returned a per-session placeholder. With the new policy, the digests of `gh auth token`, `git credential fill` and `hosts.yml` all equalled the synthetic token's digest. `git ls-remote` of a public repository exited 0. `git push --dry-run` reached GitHub, which answered with its own 401 "Invalid username or token". `gh api` reached GitHub and got its 401. An unlisted host stayed blocked. Removing only the mask left `gh` and the helper with "permission denied", so the `Read()` deny had to go as well. The guest was deleted and nothing was published.

The offline suite passed with 306 tests and five skips, and lint, strict OpenSpec validation and the diff check passed. An independent review of `7ba9d83` passed with fixes, which are in `33e4872`: the blocked-host scenario now rests on the existing allowlist instead of a suite probe, the Codex and credential-helper wording was corrected, the strict option text in `docs/security.md` was fixed and a hung sandbox probe reports `timeout`.

CI run 53220358336 on `7ba9d83` passed. Validate took 3m46s and 5m9s, `e2e` 10m21s and `e2e-full` 38m43s. The `e2e-full` log shows "GitHub plugin reports running: no detail", "Claude sandbox verified the worker's GitHub login, Git and gh discovery", "Shared GitHub login checks passed", "controller login: match" and the controller-login survival lines. `33e4872` has not run in CI yet.
