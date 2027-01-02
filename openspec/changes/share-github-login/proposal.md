# Proposal

## Why

Claude Code on the worker cannot push to GitHub. Its sandbox masks the GitHub CLI token. Git sends the masked value inside base64 `Authorization: Basic`, which the sandbox proxy cannot substitute, and GitHub's Git endpoint accepts only Basic authentication. Codex and Pi push because they read the real token through the `gh` credential helper. The worker image does not configure it. BB Box's enrolment access setup writes it to `~/.gitconfig`. Giving Claude's sandbox the same access is simpler than adding a service in front of GitHub.

BB's GitHub plugin has a related problem on the controller side. It runs `gh` inside the controller container, which has no `gh` binary and no login, so the plugin reports that the GitHub CLI is missing. It needs the login that the worker already holds.

## What Changes

- Claude Code's sandbox uses the worker's `gh` login for Git and the GitHub API, as Codex already does. Remove the token mask rule and the `Read(~/.config/gh/hosts.yml)` deny from the managed Claude policy, and add `github.com` to the allowed domains beside `api.github.com`. The worker's `~/.gitconfig` already has the `!gh auth git-credential` helper. A real Claude Code test showed that removing only the mask leaves `gh` and the helper with "permission denied", so all three edits are needed.
- **BREAKING** (security posture): every sandboxed Claude command can read the real GitHub token and reach `github.com`. This is the exposure Codex already has. Document it plainly.
- Install a pinned GitHub CLI in the controller image. On each deployment, copy the worker's GitHub CLI login file (`~/.config/gh/hosts.yml`) byte for byte to the controller's persistent home with owner-only permissions. Nothing contacts GitHub when it is written. Remove it only when the worker explicitly reports no login. Reload an installed GitHub plugin when the file changes. Enabling the plugin and its repository settings stay under UI control.
- Report the controller login in `just plan`, `just deploy` and `just status` as match, missing login, differs or unknown, without showing any value. Neither `plan` nor `status` changes anything.
- Verify both in the full VM suite with synthetic credentials only.

Goals: Claude can push with the owner's login, and BB's GitHub plugin works with the same login. Non-goals: a repository allowlist, protections on `main`, a second token, hiding the token from Codex or Claude, and a relay or any other extra service.

## Capabilities

### New Capabilities

- `github-access`: how agents use the worker's single GitHub CLI login for Git, and how the controller's GitHub CLI follows that login.

### Modified Capabilities

- `security-isolation`: the credential requirement states that Claude's sandboxed commands can read the GitHub token and reach `github.com`, the same exposure as Codex, and that the controller's persistent home holds a copy of the login file.
- `vm-verification`: the full suite proves Git with the real login from Claude's sandbox and the controller's shared login, without real credentials.

## Impact

- New: `controller/install-gh.sh`, `controller/write-gh-hosts` and `scripts/github_login.py`.
- Changed: `Dockerfile` and `.dockerignore`, `scripts/host.py` and `scripts/deploy.py` (bundled module, login report and sync), `security/claude-policy/candidate.json`, `.github/workflows/validate.yaml`, the VM suite (`vm/`) and tests, and the docs on security, agents, operations, the development engine, third-party components and VM.
- A policy change rebuilds the worker through BB Box, as any worker image change does. A controller image change replaces the controller.
- Dependencies: the GitHub CLI release by version and checksum in the controller image.
- Operations: after `gh auth login` or a token change the owner redeploys to refresh the controller's copy. The owner lists repositories in the GitHub plugin's Extra repositories setting, because the controller cannot see project folders on the worker.
