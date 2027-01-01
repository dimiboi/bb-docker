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

- [ ] 4.1 Run `just test`, `just lint`, `git diff --check origin/main..HEAD` and `openspec validate --all --strict`, and let CI run the Validate, `e2e` and `e2e-full` checks. Do not archive until the PR is approved.
