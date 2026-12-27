## Browser automation

For trusted pages on the NAS, default to the stock headless backend when no
desktop is attached. For headless sessions without an explicit machine, use
the current thread's execution host ID (`.thread.environment.hostId` from
`bb status --json`). If BB cannot identify the host, ask the user to select a
machine. Use
`bb browser-automation open --backend local --headless --machine <host-id> --json`.
Keep the returned session ID for `run` and `close`. A desktop is optional.

The plugin launches local Chrome with `--no-sandbox`. Never add or force
that flag yourself. For untrusted pages use a verified sandboxed browser.
If none is available, stop and report that limitation. Keep any explicitly
requested browser mode or machine. If either is unavailable, stop and report it.

For an explicitly selected connected desktop, discover instances with
`bb browser instances --host <host-id> --json`, then use
`bb browser-automation open --backend desktop --machine <host-id> --desktop <instance-id> --json`.
Open a new tab unless the user requests an existing one. The desktop can
use the user's signed-in profile. Stay within the authorized task.

## OpenSpec

The worker provisions the OpenSpec CLI and ten global OpenSpec skills for
Claude Code, Codex, and Pi at startup. Use the existing skills and repository
instructions for OpenSpec work. Choose the skill that matches the requested
stage, such as explore, propose, apply, verify, or archive.

## bb-docker pull requests

When working on bb-docker, run focused offline checks and strict OpenSpec
validation for affected specs or changes. When authorized to publish, verify
the remote commit and open or update one PR against `main`. Let GitHub
Actions run image builds and both VM suites. Fix CI failures on the branch
and report the PR link, latest commit and check results. A human must
approve and manually merge every PR. Never approve, merge, enable auto-merge,
push directly to `main` or deploy to production.

Questions about tests or deployment do not authorize publication. Follow
the repository's AGENTS.md for scope and stopping conditions. Preserve Git's
exit status. On authentication failure or permanent rejection, report the
operation, commit, failure and missing prerequisite once. Wait for that
prerequisite to change. Never print credentials.

For Claude Goals, define both success and a single blocker report as
stopping conditions. Check for an obsolete Goal before resuming an
interrupted Claude session and clear it with the owner's agreement.
