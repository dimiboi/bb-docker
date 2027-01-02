# Security Isolation Specification

## Purpose

Define the trust boundaries of a single-owner deployment, the protections applied to agent commands and the optional development engine, and the conditions for recovering those protections.

## Requirements

### Requirement: Administrative authority stays within the trusted deployment boundary

The operator MUST trust the controller, plugins, policy loaders, repositories and agents. The controller and plugins can administer the host through its Docker socket. Threads share a worker account and containers share the host kernel. Mutually untrusted workloads MUST use separate infrastructure.

#### Scenario: Worker and policy loaders start

- **WHEN** deployment starts these containers
- **THEN** the worker MUST run without privileged mode, added capabilities, the host Docker socket or host project mounts
- **AND** loaders with authority to add kernel policy MUST use read-only roots and have neither network access nor the Docker socket

#### Scenario: An agent needs Docker

- **WHEN** a worker task needs to build images or run containers
- **THEN** the worker SHALL keep the host Docker socket outside its boundary, with the optional rootless development engine available when configured

### Requirement: Controller access requires sign-in

The controller SHALL require sign-in before exposing its bridge listener. Host publication SHALL be limited to loopback. Remote client access SHALL use outbound BB Connect and require authenticated pairing. The worker SHALL reach the controller over the Docker bridge. The worker bridge can also reach host, LAN and tailnet services depending on routing and firewall rules, and the deployment supplies no host-wide egress firewall.

#### Scenario: A remote client joins

- **WHEN** the owner adds a remote client
- **THEN** the owner MUST sign in and pair it privately without opening an inbound host port

#### Scenario: A paired device is lost

- **WHEN** the owner loses a paired client
- **THEN** the owner MUST remove that client from BB's device settings

### Requirement: Agent commands retain their provider-specific boundaries

The worker SHALL enforce AppArmor and seccomp. In the documented sandboxed versions and modes, Codex and Claude Code SHALL restrict project writes to the checkout and deny reads of selected provider and machine credentials. Claude Code MUST enforce credential restrictions for both shell and native file access.

#### Scenario: A sandboxed command accesses the network

- **WHEN** a provider runs a command in the documented sandbox
- **THEN** Codex workspace mode SHALL use the worker network without provider filtering and Claude Code SHALL use a filtered network where Auto may approve additional destinations per command
- **AND** neither provider guarantees LAN or tailnet isolation

#### Scenario: A command can see other worker processes

- **WHEN** agents share a worker
- **THEN** operators MUST keep secrets out of command-line arguments because sandboxed commands can see worker processes and their command lines

#### Scenario: A task leaves the usual command sandbox

- **WHEN** an operator selects Codex Full Access, uses Pi or delegates a command
- **THEN** the operator MUST account for wider access because Full Access disables the command sandbox, Pi has no configured command sandbox and delegated children may have broader permissions

#### Scenario: Claude Code uses the BB session relay

- **WHEN** a managed Claude session supplies the loopback relay, session token and inline settings
- **THEN** the launcher SHALL allow session-scoped BB CLI access, including delegation, through the filtered network with sandboxing intact

#### Scenario: Claude Code cannot establish its command sandbox

- **WHEN** the managed Claude Code policy is active and the sandbox is unavailable
- **THEN** the command SHALL fail without unsandboxed fallback

#### Scenario: A sandboxed provider is upgraded

- **WHEN** a provider or sandbox policy changes
- **THEN** the operator MUST verify the boundary with a real provider command in the intended mode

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

### Requirement: Browser automation respects the sandbox of the actual session

The stock local Browser Automation session SHALL be used only for trusted pages because that launch path disables Chrome's sandbox. Untrusted pages MUST use a verified sandboxed browser. Sandbox verification MUST cover the browser session's launch mode. A standalone renderer check does not establish a plugin session's sandbox. An explicitly chosen browser mode or machine MUST be honored.

#### Scenario: A paired desktop lacks an available browser

- **WHEN** the requested desktop has no connected enrolled machine or matching browser instance
- **THEN** desktop control is unavailable and the operator MUST NOT silently switch hosts or modes

#### Scenario: The requested page is untrusted

- **WHEN** an untrusted page requires a browser and no verified sandboxed browser is available
- **THEN** the operator MUST leave the page unopened in the unsandboxed session

### Requirement: Development Docker is a separately confined shared service

The optional daemon SHALL run rootless in a sibling container with separate AppArmor and seccomp policies and persistent data independent of the worker. Nested container permissions MUST stay on the engine. Relaxed system path masks and a shared host kernel make it unsuitable for hostile workloads. The API SHALL require mutual TLS from the configured bridge source range and publish no host port.

#### Scenario: Several clients share the daemon

- **WHEN** development clients have valid credentials
- **THEN** they share control of all engine containers, images and volumes

#### Scenario: An unauthenticated client reaches the engine endpoint

- **WHEN** a bridge client connects without a trusted client certificate
- **THEN** the engine SHALL refuse API access

#### Scenario: A development container connects outside the engine

- **WHEN** a development container initiates outbound traffic
- **THEN** the engine SHALL allow public HTTP and HTTPS and local resolver traffic, block private, special-use and explicitly configured IPv4 ranges, and disable IPv6 on its outer network
- **AND** the operator MUST explicitly account for any local ranges beyond the built-in blocks, since this policy applies to the engine only

#### Scenario: An existing engine loses its deployment configuration

- **WHEN** the operator removes the engine settings file while the engine still exists
- **THEN** SSH deployment rejects the removal and disabling the engine requires a separate migration

#### Scenario: The shared bridge needs recovery

- **WHEN** the worker and engine depend on a bridge that must be restored
- **THEN** the operator MUST restore the bridge and confirm its subnet and firewall before bringing back the worker and engine, preserving the engine volume

### Requirement: Engine TLS identities have a controlled lifecycle

The operator MUST keep the CA signing key private and outside containers, images and repositories. The daemon SHALL use protected read-only server credentials. The worker SHALL keep its client key in private persistent state. Reissue leaves the previous certificate valid until expiry under the same CA.

#### Scenario: Provisioning targets a worker

- **WHEN** provisioning creates a client context
- **THEN** it MUST require exactly one running worker identified by persistent label and expected name and refuse to overwrite an existing context
- **AND** the operator MUST verify rootless API access from the worker over mutual TLS after provisioning or replacement

#### Scenario: A client certificate needs ordinary renewal

- **WHEN** the client certificate needs renewal and the key has remained private
- **THEN** the operator MUST switch away from the old context while idle, replace that context and verify the replacement client

#### Scenario: A TLS key is lost

- **WHEN** a key is lost and the old credential must stop working
- **THEN** the operator MUST rotate the CA and both endpoints, recreate the daemon with its data retained and verify the replacement client

### Requirement: Policy recovery preserves enforcement

The loaders SHALL add missing AppArmor profiles and accept existing profiles only in enforce mode. Loader checks establish only profile name and enforcement mode. Changed rules under the same name can leave the old policy active. Rule changes MUST use versioned profile names and matching consumers. If required policy cannot load, the operator MUST stop affected startup and restore enforcement before use.

#### Scenario: Docker starts a container before its profile is loaded

- **WHEN** controller startup finds an identified exited worker or engine with the expected missing-profile error
- **THEN** automatic recovery SHALL retry only that container after its corresponding loader is ready
- **AND** unrelated exits or ambiguous targets MUST be left for operator diagnosis
