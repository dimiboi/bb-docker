# Spec Delta

## MODIFIED Requirements

### Requirement: Credentials stay private and provider access is explicit

The owner MUST sign in interactively on the worker and keep account data, keys, private settings and backups in protected state outside tracked files, images and diagnostic output. GitHub logins MUST use narrowly scoped permissions. Both authenticated provider paths retain the account's granted permissions.

#### Scenario: A GitHub CLI login is present

- **WHEN** Codex shell commands use the default policy
- **THEN** they can read the token and the operator MUST deny the login file explicitly if that exposure is unacceptable

#### Scenario: Claude Code authenticates to GitHub

- **WHEN** a Claude Code command runs in the managed sandbox
- **THEN** it SHALL be able to read the real GitHub token in the login file and reach `github.com` and `api.github.com`, the same exposure as Codex
- **AND** the operator MUST treat any sandboxed Claude command as able to act with that login and to send data to GitHub
- **AND** other destinations SHALL stay limited to the sandbox allowlist

#### Scenario: The controller uses the GitHub CLI

- **WHEN** deployment copies the worker's GitHub CLI login file to the controller
- **THEN** the controller's persistent home SHALL hold that file, including every host and account in it, with owner-only file permissions
- **AND** the operator MUST protect controller data backups as containing the GitHub login

#### Scenario: The Claude policy leaves the GitHub login file readable

- **WHEN** the managed Claude policy is reviewed
- **THEN** it SHALL contain no rule that masks the login file and no permission that denies reading it, because either one stops `gh` and the Git credential helper from using the login

#### Scenario: A credential reaches a repository

- **WHEN** a secret is committed to a repository
- **THEN** the owner MUST revoke or rotate it before handling repository history
