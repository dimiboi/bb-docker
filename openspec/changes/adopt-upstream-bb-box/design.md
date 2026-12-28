# Design

## Context

BB 0.52.0 records both the requested Git source and the resolved revision. It cannot switch an existing commit-pinned managed install to a different source while preserving its state. The owner already completed that transition separately. The current NAS controller runs upstream BB Box with the original worker and home. Its last verified deployment still carries the fork's source check.

The other migration in this repository copies a worker's writable-layer home to a volume. It serves a different purpose and cannot change the plugin source. The supported installation already uses its own labelled home volume.

## Goals / Non-Goals

Use the same upstream revision for fresh installs, existing managed workers, production builds and VM tests. Reduce worker management to creation, verification, reconciliation, guarded replacement and recovery.

Keep controller-only installs, explicit adoption, backup schema 1, existing retention, the development engine and sandbox policies. Exclude automatic plugin upgrades, database edits, NAS-specific exceptions, new recovery commands, deletion of old state and production operations.

## Decisions

### Keep the existing exact Git contract

Use [v0.6.1](https://github.com/ahkohd/bb-box/releases/tag/v0.6.1) as the reviewed release. Use these immutable inputs.

| Input | Value |
| --- | --- |
| Git origin | `https://github.com/ahkohd/bb-box.git` |
| Commit | `6f4e3ff86e853e7d385956ea6c1a3bce7885d413` |
| Archive | `https://codeload.github.com/ahkohd/bb-box/tar.gz/6f4e3ff86e853e7d385956ea6c1a3bce7885d413` |
| Archive SHA-256 | `413ca01ab11441531a4aa094c67eee18e61515ab90017407ffe9e6888a9733be` |

Keep the release-local constants in `scripts/box.py`, `worker/build.sh` and the fast VM fixture aligned with a cross-file test. This preserves standalone shell builds and the ability to load each retained release's own Python module. A shared runtime configuration loader would add dependencies to all three paths.

Check both `git:<origin>@<commit>` and BB's resolved `<origin>@<commit> (<first 12 hex digits>)`. A tag or semver selector changes the requested identity even if it resolves to the same commit. Accepting a fork as an alternative would leave deployments unable to verify a single source. Use the supported install command only on an eligible fresh setup. Preserve the existing status, enablement and configuration revision checks. Report mismatches without uninstalling or repinning.

### Let the worker image change normally

The reviewed archives have identical bytes and modes for all 46 setup files selected by the build. Continue verifying the upstream archive before extraction and update the base source URL and revision labels. Keep the HTTPS build adjustments and Claude Code 2.1.353 override. Both upstream architectures still seed 2.1.341, which fails the Docker TLS exclusion. Existing homes retain BB-managed tools.

The changed build script and Dockerfile contribute to `worker_inputs`. Reuse the existing image cache rules. Plan can report a pending build and comparison before an image ID exists. Apply rebuilds through BB Box on a different image ID or effective policy, with the usual idle, backup and identity checks. Reusing a fork image under an upstream label would conceal its provenance. Compare against the generated browser seccomp profile, which includes the three filtered Chrome clone rules.

### Remove the copy path and retain the ownership checks

Remove the recipe, client and host dispatch, migration module, special worker and Codex branches, receipt creation, resume handling and migration-only fixtures. Preserve the useful ownership and mount checks from `scripts/migrate.py` in ordinary worker validation.

Before rebuilding or starting an existing managed worker, obtain the installation ID from `bb box install-id --json`. Require the worker and volume installation labels to match that live value as well as the expected box, home role and recorded enrollment. Reject an unavailable or malformed ID. Two Docker labels can agree with each other while identifying a different installation.

Check Docker mounts and `HostConfig.Tmpfs` by normalized path component. The sole mount overlapping `/home/box` must be the writable volume `bbbox-<box-id>-home` at that exact location. Ancestor mounts and nested mounts can hide content from the volume backup. A sibling such as `/home/box-tools` is unrelated. Recheck before replacement and verify the result, including lineage, home and reconnection.

Do not treat an interrupted migration as a successful adoption. Keep the existing first-adoption refusal for evidence of an unfinished copy, with guidance to preserve state for manual recovery. It needs no receipt parsing or resume command. Leave historical files private and untouched. Retain archive validation and readback shared by backup and restore, including ownership, hardlinks, extended attributes and the narrow archive-bit exception. The worker startup logic that preserves personal OpenSpec launchers is independent of home copying.

### Limit recovery before the plugin can be checked

Keep release selection unchanged. Plan and deploy use the candidate. Status and recover use the verified current release. Rollback uses its recorded predecessor. Exercise the actual retained-module loader in an offline test with a fork-pinned current release, both upstream CLI source fields and the original volume-backed worker on its prior image. A fresh VM alone cannot reproduce this combination.

With a reachable controller, reject incompatible pins before changing the worker, engine, tags or release pointers. When the controller is stopped, allow only the verified controller and its required loader to be prepared and started before checking sign-in, idleness and the selected pin. Defer both preservation and target retags for the engine and engine policy until those checks pass. Preserve the existing boot hook's sole exception for an exactly identified container that failed to start because its AppArmor profile was missing and whose loader is now ready. A normally stopped worker stays stopped on refusal. Report what restarted and leave pointers unchanged.

### Check restore eligibility before any downtime

At publication of a verified managed release, record its declared public BB Box origin and full commit in the release metadata from its checked plugin constants. During capture, use the validated installed `current` release and its declaration. Compare both live CLI source fields just before stopping services and confirm the captured pointer still identifies that release. A candidate SHA, an image label or the archived `previous` release cannot establish this match. No fork-specific parser, database access or execution of archived code is needed for the decision.

For a captured worker with a current release, add an optional `bbBoxCompatibility` object to the checksummed schema-1 manifest. Bind the result to `releases.current` with a release ID and a status. Store no raw CLI output.

| Status | Evidence at capture | Use |
| --- | --- | --- |
| `match` | Both requested and resolved sources agree with the validated declaration | Eligible for normal restore checks |
| `mismatch` | A complete observation conflicts with the declaration | Manual recovery only |
| `unknown` | Missing declaration, incomplete observation, unavailable controller or unproven release binding | Manual recovery only |

Keep capture verification independent of restore eligibility. Preserve verified mixed captures and offline pre-restore snapshots. Mark restricted captures in command output and generated `RESTORE.md` without suggesting an ordinary restore command. A preservation-only backup can satisfy the existing pre-deploy capture requirement. Retain ordinary integrity, idle and failure checks and the existing three-backup automatic rotation.

In the reviewed checkout's restore command, validate the selected backup, then require a well-formed `match` bound to its own current release whenever both `worker.present` and `releases.current` select worker reconciliation through a release. Missing historical observations count as unknown. Reject invalid or unbound evidence before taking a pre-restore snapshot, stopping services, retagging images or writing state. Leave controller-only and no-current restore paths unchanged. For an eligible selection, still require the verified snapshot, exact images and normal identity and health checks. An offline snapshot being preservation-only does not invalidate a compatible selected backup.

### Use the two ordinary VM lifecycles

The fast guest opts out of worker management and provisions a reduced worker. Keep that fixture with a mounted home and read only the two startup scripts from the exact upstream cache directory. Verify the installed source even on reuse. Drop the second guest and injected interruptions. Running managed recovery in the unmanaged guest would miss the managed code path.

The full guest creates a managed worker through deployment. After engine provisioning, seed a persistent marker, stop the worker through BB Box and recover the unchanged release. Compare the container, image, box, enrollment, home, marker and engine access. Keep the separate image-change rebuild, restore, rollback, sandbox and cold-boot tests. Verify the full suite's manual backup records a match for its current release before exercising restore.

## Risks / Trade-offs

- **Incompatible release history** → Until the first upstream release is published, recovery still selects the fork. After publication, rollback can still select it. Keep strict source checks and follow the interruption procedure below.
- **Restricted backup use** → Older managed backups without evidence require manual recovery. Use the new reviewed checkout for restore because older clients lack the guard. Preserve separate transition material outside automatic rotation and protect later work, including linked worktrees under excluded home paths.
- **Loss of automatic migration** → Operators with unsupported homes must preserve the original worker and independently protect their files before considering any separate migration. Removing the tool does not authorize cleanup.

## Migration Plan

These are owner operations after review and merge.

1. Before deployment, compare both fields from `bb plugin source bb-box` with the exact upstream pin. Check the installation ID, worker identity, enrollment, mounts, retained images and backups. Protect excluded files separately. Review `just plan` and stop on unexplained drift or a proposed new machine for the existing box.
2. Deploy in an idle window. Expect a new worker image and likely container replacement. The first automatic capture may pair upstream data with a fork-era current release. Keep that capture for manual recovery.
3. If interrupted, determine which release is current and which services stopped. Preserve both generations. Ordinary deploy rejects stopped services. When the selected pin is incompatible, have the owner verify exact retained image IDs, container identities, mounts and policies before restarting only the confirmed original services needed for checks. With BB healthy, recheck the upstream source, sign-in, idle queues, installation, enrollment, home and effective sandbox policy. Start the same stopped worker through BB Box, verify engine access, then review the plan and retry the same upstream candidate. Stop for manual investigation if any image is missing, a replacement is uncertain or any check fails. Never repin the plugin or switch back to stale controller data.
4. After publication verify the original machine, home, worktrees, sign-ins, sandbox and rootless engine. Confirm `just status` passes and repeat deployment is idle. Take a fresh manual backup, verify a `match` bound to the new current release and retain its images. Use rollback only with a compatible predecessor.
