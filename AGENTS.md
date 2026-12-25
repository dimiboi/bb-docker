# Working on bb-docker

Make the deployment reproducible from a reviewed commit and explicitly
preserved state. Change this repository first. Never configure the NAS by
hand to make a deployment work.

Use these principles both when designing changes and when reviewing them.

## Pull requests

A human must approve and manually merge every pull request. Agents may
open and update PRs, address review feedback and monitor CI. Never approve
or merge a PR, enable auto-merge or push directly to `main`.

Run focused offline tests, `git diff --check` and relevant strict OpenSpec
validation before publishing. Check the remote branch and existing PR,
verify the pushed commit and open or update one PR against `main`. On an
authentication failure, report the blocker once and wait for access to
change. Never print credentials or retry an unchanged failure.

Let GitHub Actions run image builds and both disposable VM suites on
every PR. Do not skip CI. Fix failures on the PR branch and hand the PR
link, latest commit and results for Validate, `e2e` and `e2e-full` to a
human for review. Production deployment is a separate owner operation.

## Scripts

Keep control flow, assertions and independently testable logic in standalone
scripts so their own linters and tests can check them. Pass arguments directly
from the caller. Short, straightforward inline commands are fine.

Stage new files and run `python3 scripts/check_scripts.py origin/main` before
publishing. Validate checks new and changed embedded programs against the PR
base. Review the diff for cases the syntax checks miss, including generated
scripts and commands assembled from fragments.

## Deployment principles

1. **Build immutable images.** Install worker tools, launchers and sandbox
   policies at image build time in system paths such as `/usr/local` and
   `/etc`. A mounted home can hide files shipped under `/home/box`. Never
   depend on installing packages or patching files in a running container.
   BB Box seeds Claude Code, Codex, Pi and the BB machine app in the home
   for BB's updater. Treat those upstream-managed versions as runtime
   inventory. Rebuilding the image cannot update an existing home.

2. **Make containers disposable.** Treat every container's writable layer
   as temporary. Give each durable path a named volume or bind mount and
   document its purpose, backup and restore procedure. Keep controller
   state in `data/`, development engine data in its own volume and worker
   state in a per-box home volume. Preserve checkouts, sign-ins, machine
   identity and client certificates across rebuilds.

3. **Declare the desired state in Git.** Version Compose, BB settings,
   plugins, BB Box configuration, non-secret machine environment, agent
   instructions and skills. Read live BB state through the CLI and apply
   only the differences through supported commands. Never edit BB's database
   directly. A second deploy of the same revision should have nothing to do.

4. **Keep secrets private.** Store credentials in protected host files or
   persistent state. Keep them out of Git, images, plans, logs and test
   output. Leave interactive sign-in to the owner.

5. **Pin build and deployment inputs.** Record exact versions, commits or
   image digests for base images, tools, plugins and other dependencies.
   Make upgrades reviewable and retain the previous images for rollback.

6. **Expose drift.** For each managed setting, make `just plan` preview
   changes without applying them, `just deploy` apply the reviewed commit,
   and `just status` report differences between the live system and the
   deployed release. Include the worker image and configuration.

7. **Prove rebuilds end to end.** Cover deployment decisions in `just test`.
   For lifecycle changes, extend `just e2e` in the disposable VM. Rebuild
   onto a different image, verify the new tools and effective sandbox
   policies, and check that the same BB machine reconnects with its files
   intact. Exercise failure recovery and rollback. Rolling back a release
   must leave persistent data in place.

8. **Preserve least privilege.** Follow the [security model](docs/security.md).
   Keep the worker unprivileged, enforce AppArmor, seccomp and provider
   sandboxes, and keep the host Docker socket out of the worker. Use the
   separate rootless engine over mutual TLS for agent Docker workloads.

9. **Prefer established tools.** Let Compose manage services, BB manage its
   configuration and BB Box own worker creation, rebuild and recovery. Keep
   custom code focused on release coordination and project-specific checks.
   Revisit Ansible if we take on multiple hosts or substantial host provisioning.

10. **Fix root causes by default.** Use evidence to identify the cause of a
    failure, fix it where it originates and verify the original failing
    operation. Use a workaround only with the user's explicit approval for
    that specific issue. An existing workaround or approval for another
    issue grants no permission. Document each approved workaround in the
    repository, including its purpose, limitations and removal criteria.

## Before replacing a worker

Verify that the pinned BB Box version supports `home-volume` and that the
existing home is actually on the box's own volume. Enabling the setting
alone does not migrate files. If the home is still in the writable layer,
back it up, migrate it and verify ownership, permissions and contents before
rebuilding. Use BB Box's rebuild operation and keep the deployment checks
for active or queued work, worker identity and sandbox enforcement.
