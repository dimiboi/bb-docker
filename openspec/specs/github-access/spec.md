# github-access Specification

## Purpose

Give every agent on the worker, including Claude Code inside its sandbox, Git access to GitHub with the owner's single GitHub CLI login, and give the controller's GitHub CLI the same login.

## Requirements

### Requirement: Every agent uses the worker's GitHub CLI login for Git

The worker's Git SHALL authenticate to `github.com` through the GitHub CLI credential helper. Every agent, including Claude Code in its managed sandbox, SHALL read the real login and reach `github.com`. The Claude policy SHALL NOT mask the login file or deny reading it, and SHALL allow `github.com` beside `api.github.com`. Other hosts stay limited by the existing sandbox allowlist (`allowedDomains`), which this change only extends with `github.com`.

#### Scenario: Claude Code uses the login from its sandbox

- **WHEN** a Claude Code Bash command in the managed sandbox runs `gh auth token` or `git credential fill` for `github.com`
- **THEN** each SHALL return the worker's real token, not a placeholder
- **AND** `git ls-remote` of a public GitHub repository SHALL succeed
- **AND** a push to a GitHub repository SHALL send the real token and be judged by GitHub

#### Scenario: GitHub discovery works in a checkout

- **WHEN** a sandboxed Claude command runs `gh repo view` in a checkout whose origin is an `https://github.com/` URL
- **THEN** `gh` SHALL get past repository discovery and reach the GitHub API

#### Scenario: Other hosts stay limited by the allowlist

- **WHEN** the managed Claude policy is reviewed
- **THEN** `allowedDomains` SHALL list only `github.com` and `api.github.com`, and the existing sandbox SHALL enforce it for every other host
- **AND** the suite SHALL NOT probe an unlisted host, because the sandbox answers such a connection with a BB approval prompt that would hold the turn, so enforcement rests on the sandbox and on the manual evidence from the policy test

#### Scenario: Codex and Pi

- **WHEN** Codex or Pi fetches or pushes a GitHub remote
- **THEN** it SHALL keep using the same login through the same helper, which this change does not alter and its tests do not cover

### Requirement: The controller's GitHub CLI shares the owner's login

The controller image SHALL include a pinned GitHub CLI able to read the worker's login file, and each deployment SHALL copy the worker's GitHub CLI login file unchanged into the controller's persistent home without contacting GitHub. The copy SHALL be owner-only and atomic, SHALL stay out of arguments, output, images, Git and release records, and SHALL be removed only when the worker's GitHub CLI reports explicitly that it has no login.

#### Scenario: The GitHub plugin is installed and the worker has a login

- **WHEN** deployment finishes with a worker login
- **THEN** the controller's GitHub CLI SHALL report the same token for `github.com` as the worker's
- **AND** the GitHub plugin SHALL find the GitHub CLI installed with the worker's login file

#### Scenario: The worker login changes or disappears

- **WHEN** the owner signs in again or signs out on the worker and then deploys
- **THEN** the controller SHALL use the new login file or have none accordingly
- **AND** deployment SHALL reload an installed GitHub plugin so it picks up the change without a controller restart, and a failed reload SHALL be a warning

#### Scenario: The controller is replaced or restarted

- **WHEN** deployment rebuilds or recovers the controller with an unchanged worker login
- **THEN** the controller's GitHub CLI SHALL keep its login and deployment SHALL write nothing for it

#### Scenario: The GitHub plugin is not installed

- **WHEN** the owner has not installed the GitHub plugin
- **THEN** deployment SHALL still copy the login file and SHALL neither install nor configure the plugin

#### Scenario: The worker's login state cannot be determined

- **WHEN** the worker or the controller is not running, or the worker's GitHub CLI fails for any reason other than reporting no login
- **THEN** deployment SHALL leave the controller login unchanged, report the state as unknown and finish without failing

#### Scenario: The owner previews or checks a deployment

- **WHEN** the owner runs `just plan` or `just status`
- **THEN** the output SHALL state whether the controller's GitHub CLI login matches the worker's login, is missing, differs or is unknown, without showing any value
- **AND** a difference or missing login SHALL NOT make the command fail, and neither command SHALL change the controller
