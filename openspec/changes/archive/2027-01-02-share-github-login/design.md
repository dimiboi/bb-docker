# Design

## Context

Claude's managed sandbox masks `~/.config/gh/hosts.yml`, so its shell sees a per-session placeholder instead of the token. A trusted TLS proxy swaps the placeholder for the real token on `api.github.com`. Git over HTTPS sends the token inside a base64 `Authorization: Basic` header, and the proxy cannot substitute there. Git therefore cannot authenticate, while Codex and Pi read the real token through `gh auth git-credential`. The controller has no `gh`, so BB's GitHub plugin cannot work there.

## Decisions

### Claude's sandbox reads the real login, like Codex

Remove the mask rule and the `Read(~/.config/gh/hosts.yml)` deny, and add `github.com` to `sandbox.network.allowedDomains`. A test with real Claude Code 2.1.353 on a deployed worker and a synthetic token showed:

- With only the mask removed, Claude still applies the `Read()` deny to shell commands. `gh` and the credential helper fail with "permission denied".
- With the mask and the deny removed and `github.com` allowed, `gh auth token` and `git credential fill` return the real token, `git ls-remote` works and `git push --dry-run` reaches GitHub and gets its own 401 "Invalid username or token". A host that is not allowed, such as `example.com`, is still blocked.

The worker's `~/.gitconfig` holds the `!gh auth git-credential` helper because BB Box's enrolment access setup writes it (pinned bb-box 13c8c97, `src/core/in-box.ts`: it runs `gh auth setup-git` and falls back to `git config --global --add credential.https://github.com.helper '!gh auth git-credential'`). The worker image does not configure it, and no Git configuration changes here. Everything stays in the managed policy that the image already ships.

### Why the Git relay was dropped

An earlier design put an Envoy relay in front of GitHub that added the login to Git requests, so Claude never saw the token. The implementation worked but cost a Compose service, a credential volume, a host firewall rule, a URL-rewriting system Git configuration and a large VM suite. It also broke `gh repo` discovery, because `insteadOf` rewrote the origin URL to a host `gh` does not know, and the Codex review found further edge cases. The relay protected the token only from Claude and left it readable by Codex and the rest of the worker, so the boundary was partial. The owner decided to give up that partial protection and use the login directly for every agent. The earlier work is not kept in this repository.

### The controller mirrors the login file

The controller image includes the same GitHub CLI release as the pinned BB Box worker image, installed from a checksummed archive. `scripts/github_login.py` reads the worker's token with `gh auth token --hostname github.com` as `box`, and only if that reports a login it copies `hosts.yml` byte for byte into the controller through `write-gh-hosts` on stdin. That helper writes a private temporary file and renames it. The copy follows every host and account the worker's `gh` knows, so the controller needs no mapping logic. Nothing contacts GitHub. Only gh's explicit "no oauth token found" result removes the controller file. Every other failure, such as a stopped worker, leaves it as it is and reports `unknown`, and deployment still finishes. After a change, deployment reloads an installed GitHub plugin so it probes again. A failed reload is a warning.

`plan` and `status` compare digests and never write. A missing controller file reads as `differs`. Neither command fails for a difference, because the login is owner state and not part of the reviewed release.

### Secrets stay out of arguments and output

The token and the file travel only in memory and on stdin. Reports print only state names. Tests use synthetic tokens and assert they never appear in arguments, output or release records.

## Risks

- Every sandboxed Claude command can read the token and send data to GitHub. This matches Codex. Mitigation: a narrowly scoped login and documentation of the exposure.
- The controller's data directory holds a copy of the login file for every host and account in it. Mitigation: owner-only permissions and a note that backups hold the login.
- Pinning `gh` twice (the worker image's BB Box release and the controller image) can drift. Mitigation: a VM check compares the two `gh --version` outputs.
