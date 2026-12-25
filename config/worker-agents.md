## Browser automation

For trusted pages on the NAS, default to the stock headless backend on
`dev-box` when no desktop is attached. Use
`bb browser-automation open --backend local --headless --machine dev-box --json`.
Keep the returned session ID for `run` and `close`. A desktop is optional.

The plugin launches local Chrome with `--no-sandbox`. Never add or force
that flag yourself. For untrusted pages use a verified sandboxed browser.
If none is available, stop and report that limitation. Never silently change
a requested browser mode or machine.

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

For bb-docker, a question about testing or deployment grants no authority
to publish. Use ordinary tasks for one-off pushes. When using Claude Goals,
define the success evidence and a single blocker report as alternative
stopping conditions. Capture Git's status before filtering output. On a
permanent rejection, report the operation, commit, failure and missing
prerequisite once. Stop until that prerequisite changes. Keep credential
protections in place. Check for an obsolete Goal after an interruption
and clear it with the owner's agreement before resuming.
