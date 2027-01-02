# Spec Delta

## ADDED Requirements

### Requirement: The full suite proves shared GitHub login access with synthetic credentials

The full suite SHALL check Claude Code's sandboxed GitHub access and the controller's GitHub CLI with a synthetic GitHub CLI login only. It SHALL prove that sandboxed Claude commands read the worker's login and reach GitHub, that the controller shares the login and that the login file survives recovery and cold boot. Neither suite uses a real GitHub credential or pushes to GitHub, and the suite never prints a token, only digests.

#### Scenario: Claude's sandbox reads the synthetic login

- **WHEN** the worker holds a synthetic login and a sandboxed Claude command runs `gh auth token` and `git credential fill`
- **THEN** the digest of each output SHALL equal the digest of the worker's token

#### Scenario: Claude's sandbox reaches GitHub

- **WHEN** a sandboxed Claude command runs `git ls-remote` against a public GitHub repository and `git push --dry-run` to a public repository
- **THEN** the first SHALL exit 0
- **AND** the second SHALL be answered by GitHub with its 401 "Invalid username or token", which proves the request reached GitHub without a real credential

#### Scenario: gh discovers the repository

- **WHEN** a sandboxed Claude command runs `gh repo view` in a checkout whose origin is an `https://github.com/` URL
- **THEN** `gh` SHALL get past repository discovery and reach the GitHub API

#### Scenario: The suite does not probe unlisted hosts

- **WHEN** the suite checks Claude's sandbox
- **THEN** it SHALL NOT connect to a host outside `allowedDomains`, because the sandbox answers that with a BB approval prompt that holds the turn
- **AND** the limit on other hosts SHALL rest on the existing sandbox policy and the manual evidence

#### Scenario: The controller shares the login

- **WHEN** the suite deploys with the synthetic login
- **THEN** the digest of the controller's GitHub CLI token SHALL equal the worker's
- **AND** `gh --version` in the controller SHALL equal the worker's
- **AND** the GitHub plugin status SHALL no longer say that the GitHub CLI is not found
- **AND** the suite SHALL NOT require the plugin to accept the synthetic token

#### Scenario: The login survives recovery and cold boot

- **WHEN** the suite recovers the current release and cold boots the guest
- **THEN** the controller's login file SHALL be unchanged

#### Scenario: The suite never exposes the synthetic token

- **WHEN** the suite runs
- **THEN** its output and logs SHALL contain no token, and it SHALL remove the synthetic login and any fixture it created
