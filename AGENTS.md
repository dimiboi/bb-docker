# Working on bb-docker

Make the deployment reproducible from a reviewed commit and explicitly
preserved state. Change this repository first. Never configure the NAS by
hand to make a deployment work.

Keep scripts and Dockerfiles in their own files and limit inline code to simple commands.

Use these principles both when designing changes and when reviewing them.

## Pull requests

A human must approve and manually merge every pull request. Agents may
open and update PRs, address review feedback and monitor CI. Never approve
or merge a PR, enable auto-merge or push directly to `main`.

Run focused offline tests, `git diff --check` and relevant strict OpenSpec
validation before publishing. Check the remote branch and existing PR,
verify the pushed commit and open or update one PR against `main`.

Let GitHub Actions run image builds and both disposable VM suites on
every PR. Do not skip CI. Fix failures on the PR branch and hand the PR
link, latest commit and results for Validate, `e2e` and `e2e-full` to a
human for review. Production deployment is a separate owner operation.

Publish a draft PR early and let CI run the VM suites. Do not run
`just e2e` or `just e2e-full` locally as a gate before pushing. CI is
faster, runs on the reference platform and is required anyway. Use a local
VM only to reproduce a specific CI failure, with `just vm-up` and
`just vm-test`.

For repeated local VM runs, see [the Lima build cache](docs/vm.md#reuse-a-local-build-cache).

## Scope and stopping conditions

A question about tests or deployment grants no permission to publish.
For publication, use the authorized repository, branch and operation.
Capture Git's exit status before summarizing its output. On authentication
failure or permanent rejection, report the operation, commit, failure and
missing prerequisite once. Never print credentials. Resume only when the
prerequisite changes.

Keep Claude Goals available. Use ordinary tasks for one-off pushes. When
using a Claude Goal, define two ways to finish. Provide evidence of success
or one actionable blocker report. Stop at human review. Before
resuming an interrupted Claude session, check for an obsolete Goal and
clear it with the owner's agreement.
See [Claude Goals](docs/agents.md#claude-goals).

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
   document its purpose and owner-managed data protection. Keep controller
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
   Make upgrades reviewable and protect current images until verified publication.

6. **Expose drift.** For each managed setting, make `just plan` preview
   changes without applying them, `just deploy` apply the reviewed commit,
   and `just status` report differences between the live system and the
   deployed release. Include the worker image and configuration.

7. **Prove rebuilds end to end.** Cover deployment decisions in `just test`.
   For lifecycle changes, extend `just e2e` in the disposable VM. Rebuild
   onto a different image, verify the new tools and effective sandbox
   policies, and check that the same BB machine reconnects with its files
   intact. Exercise recovery of the verified current release in place.
   Test compatible software reversions as reviewed deployments. The owner
   handles disaster recovery separately.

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

Verify that the pinned upstream BB Box supports `home-volume`. Check the
live installation ID, the worker and volume labels, enrollment and all
mounts overlapping `/home/box`. Require the box's own writable volume.
If the home is still in the writable layer or an earlier copy is
unfinished, preserve the original worker and saved state. Back up its
files separately and stop for manual review. Use BB Box's rebuild
operation and keep the deployment checks for active or queued work,
worker identity and sandbox enforcement.
