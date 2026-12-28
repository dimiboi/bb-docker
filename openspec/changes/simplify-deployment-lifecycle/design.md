# Design

## Context

The controller mounts `data/` at `/home/node`. The worker uses its own named volume at `/home/box`. The engine keeps `bb-engine_data` and reads server TLS from the host. Compose replacement and BB Box rebuild already reuse these paths. The destructive directory swaps and volume clearing belong to full restore.

Today `scripts/host.py` captures state even for a publication with no service changes. Its image-free captures still require historical Docker IDs to recreate containers and extract volumes. Meanwhile Compose builds reuse tags, a worker build can leave a receipt before apply, and unchanged services can bind files from older release directories. Removing old files by age or deleting the whole backup section blindly would break recovery.

## Goals / Non-Goals

- Keep one verified deployment and enough temporary state to finish or abandon the current attempt. Keep the four production operations `plan`, `deploy`, `status` and `recover`.
- Make ordinary upgrades cheap and protect existing thread access. Limit checks to the deployment host and its worker. Do not transfer private content.
- Exclude storage repair, state rewind, backup management, plugin repinning, historical host cleanup and automatic downgrade. Keep provider sandboxes and the rootless engine boundary intact.

## Decisions

### Preserve mounted state in place

Remove the pre-deploy capture and its restart cycle. Retain the existing deployment lock, mount, policy, authentication, identity and idle guards. Repeat mutable checks after long builds and just before disruptive actions. Fail closed on missing or ambiguous existing storage, changed installation or enrollment, incompatible plugin source, unfinished home copies and incompatible topology. Only an empty installation may bootstrap. No fallback to a new box or volume for a missing managed one.

Known destructive or incompatible changes require separate owner maintenance. For an installed BB or storage format upgrade, establish compatibility during release review before allowing it on the ordinary path. A matching mount cannot prove schema compatibility. Keep externally managed backups outside the deployer's inputs and cleanup scope. Old captures may require old images and their original tools. No conversion or reader is planned.

### Verify real thread access cheaply

Before mutating a reachable installation, page through the supported BB thread list including hidden and archived threads. Compare existing IDs and project, environment, host and archive associations after convergence. Choose a small deterministic sample of existing histories covering active-list and archived threads, an existing uploaded attachment and a worker thread-storage file when present. Check a stable historical event and compare readable bytes for the sampled files through supported BB access or the authoritative mounted paths, as the serving user. Keep only identifiers and digests for comparison, with no user content or credentials in output. Inventory alone cannot detect an unreadable upload.

Treat proven absence on a fresh or empty installation as inapplicable. An inaccessible listing or failed read is not absence. Where a worker is deliberately unmanaged, probe only the state in scope. Recovery starting offline checks access once available and reports any missing before observation. Reuse any surviving attempt evidence. Sampling provides a deployment check, not a guarantee that every file can be recovered.

### Publish current only

Use the existing private release directory and atomic current selection. Protect the exact verified service and worker images with deployer-owned tags before any build can replace a mutable tag. Record candidate ownership with the existing release metadata and worker receipts, using a small per-attempt record only for resources not yet published. Keep image identity checks, source pins and release digests for `recover`. An identical verified deploy with no pending work exits without rewriting metadata.

Only publish after service health, worker reconnection, mounted state, data access and policy checks pass. For a new revision write its verified manifest first, then atomically replace `current`. For a same-revision repair the atomic manifest replacement is the commit point. Keep the pre-publication record until success. Do not maintain a predecessor chain. The existing upstream baseline with a null predecessor is a valid starting point.

A failed build leaves the running release usable. A partial apply can leave mixed containers. Preserve the verified target and its inputs, report the failure and use `just recover` to reapply it before retrying. Keep the offline controller-first source check and first-install resume markers. After publication recovery targets the new release. An older compatible version can be deployed through a reviewed revert using the current deployer. Rebuilt images may differ. No exact rollback remains.

### Bound cleanup to assets the deployer owns

Use the same lock and one private staging location per attempt. Clean disposable scratch on ordinary exits. On the next mutating run reconcile abandoned attempts against the published selection and actual Docker inventory. Reuse valid retry inputs where possible. Never guess ownership from a timestamp or a generic temporary name.

After verification and publication, remove superseded owned host tags, obsolete worker receipts and unreferenced release trees and manifests. Check recorded IDs against tags again before removal. Preserve current and in-use images, shared aliases, all running and stopped container references, live bind sources and any still-needed recovery or bootstrap inputs. For example, a worker-only update may leave the controller using the prior release's recovery script and seccomp file. Retain that tree until the bind changes. Remove only owned tags without force. Never run global prune, delete volumes, operate on the nested daemon for cleanup or clear shared build cache.

If interrupted, the current selection determines which generation is protected. Leave enough ownership evidence to retry unfinished cleanup on the next deploy or recover, including an otherwise unchanged deploy. Report skipped or failed cleanup separately. Never roll back a successful publication because deletion failed. Plan and status stay read-only.

## Risks / Trade-offs

- Loss or corruption of persistent storage → the owner provides independent protection. Recover cannot reconstruct missing data.
- A version upgrade writes incompatible state → refuse known incompatible transitions before startup. Require release review for changes whose effects cannot be inferred from Compose.
- A stopped container pins an old image or an older policy bind remains live → retain the dependency and report why. Reclaim it after the reference disappears.
- A data probe cannot establish continuity → withhold publication and retirement, identify the failed check privately and keep the existing recovery path available.

## Migration Plan

1. Remove the disaster recovery and rollback interfaces together with their consumers. Keep shared deployment helpers and update repository guidance and specifications in the same change.
2. Exercise the existing upstream baseline and a fresh installation in disposable guests. Prove failure recovery, data continuity, cleanup and cold boot before an owner deployment.
3. Adopt the new lifecycle through an ordinary reviewed deployment. Leave existing backup directories and unknown host files untouched. Before publication use the verified current release for recovery. After publication use a reviewed compatible redeploy for software changes.
