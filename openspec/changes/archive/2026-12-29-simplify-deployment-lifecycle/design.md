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

First management of an existing worker is verification-only for the worker and newly managed settings. An unmanaged release cannot undo a resize, BB Box configuration change or controller settings write. Use the existing previews and require no such actions. Verify the exact candidate image, policy, installation and enrollment before service changes. If a candidate build is needed to establish the ID, compare it before apply. Refuse differences without relabelling the old image as the candidate. Only a later deployment may change these resources. This restriction excludes fresh bootstrap and the already managed baseline. In both adoption and managed upgrades, check the requested plugin source and resolved revision and reuse the matching plugin. A matching plugin alone says nothing about eligibility for rebuild.

For existing installations compare the running BB version with the candidate's declared version before starting candidate services. Check the live installation against its selected release where available. Refuse a version transition, a known incompatible storage change or destructive migration. These require separate owner maintenance because old images may be unable to read migrated state. Do not infer storage compatibility from mount equality.
 Keep externally managed backups outside the deployer's inputs and cleanup scope. Old captures may require old images and their original tools. No conversion or reader is planned.

### Verify real thread access cheaply

Use paginated `bb thread list --include-hidden --include-archived --json` before changing the installation. Compare the original IDs, project, environment, visibility and archive associations after convergence. BB 0.52.0 does not promise host IDs in list rows. Resolve the host via supported thread and environment views, deduplicate environment lookups and include attached environments where exposed. Preserve explicit nulls. Missing lookup results for known bindings are errors.

Choose stable historical events from ordinary and archived threads, a real upload and a worker thread-storage file where present. Use supported history reads and compare the same file bytes as the serving identities. Keep mounted reads beneath the appropriate storage roots, reject symlink escapes and stream hashes locally. Never emit filenames, event bodies, file contents or credentials. Compare original samples by identity even if ordering changes.

Treat proven absence on a fresh or empty installation as inapplicable. An inaccessible listing or failed read is not absence. Where a worker is deliberately unmanaged, probe only the state in scope. Sampling cannot prove every file is intact.

Under the deployment lock, save the original thread IDs, association digests, sample references and digests in the private pending record. Then persist a separate private marker outside scratch with a unique attempt ID, installation, starting selection and manifest digest, and a digest of the immutable comparison in that record. Use atomic writes and sync files and parent directories in order before the first live change, including an offline restart. A build intent alone does not indicate a live change.

Check the marker before any retry, recovery or cleanup. An open attempt requires the matching record and original expectations, even offline. If the entire record is gone or the binding fails, preserve the installation and stop for operator review. A missing sample still fails verification. Only a genuinely new offline recovery may record unavailable initial observations, check restored access and report the comparison limits. Preserve those limits on interruption.

### Publish current only

Use the existing private release directory and atomic current selection. Protect the exact verified service and worker images with deployer-owned tags before any build can replace a mutable tag. Use the same pending record for the attempted revision, planned owned tags and staging paths. Record intent before creating or moving tags, then record resulting IDs before using them. An intent alone cannot prove an unobserved image belongs to this attempt. Keep image identity checks, source pins and release digests for `recover`. An identical verified deploy with no pending work exits without rewriting metadata.

Only publish after service health, worker reconnection, mounted state, data access and policy checks pass. Include the attempt ID in the verified manifest. For a new revision write its verified manifest first, then atomically replace `current`. For a same-revision repair the atomic manifest replacement is the commit point. Do not maintain a predecessor chain. The existing upstream baseline with a null predecessor is a valid starting point.

On restart, only a durably selected verified manifest with the matching attempt ID proves publication. A staged manifest or equal Git revision is insufficient. For recovery without publication, durably mark the attempt complete against unchanged current only after full verification against the original comparison. In either case retire the marker before discarding samples, retaining any outstanding cleanup inventory. Completion permits idempotent removal of leftovers and a fresh comparison for a later outage. Failure or partial recovery leaves the marker open.

A failed build leaves the running release usable. A partial apply can leave mixed containers. Preserve the verified target and its inputs, report the failure and use `just recover` to reapply it before retrying. Keep the offline controller-first source check and first-install resume markers. After publication recovery targets the new release. An older compatible version can be deployed through a reviewed revert using the current deployer. Rebuilt images may differ. No exact rollback remains.

### Recover during first engine activation

An existing controller and worker may enable the engine later through `config/engine.env`, even at the same revision. When current lacks both engine services, track their first activation separately in the pending record. Before creating resources bind the attempt to the candidate, effective configuration and firewall, bridge, TLS fingerprints, intended volume, policy and exact built image IDs. Record and check ownership and identities as resources appear. Reuse verified existing storage. Allow initial volume creation only on proven first provisioning and never recreate missing or ambiguous state. Keep configuration mandatory while the engine exists.

During recovery validate live overrides and inventory, but derive the recovery service set and image IDs from current. Only the two pending additions may differ. Restore and verify current including applicable worker and original thread observations under the normal controller-first guards. Leave the additions alone, report activation pending and retain the marker, comparison, images and activation inputs. The independent boot hook remains limited to the recognized missing-profile retry of the exact existing container. If configuration precedes any activation work and no engine resources exist, report the unapplied opt-in without requiring new engine images for recovery.

Only deploy may resume the matching candidate after rechecking the binding, source, idle state, mounts, policy and actual image IDs. Preserve the original volume and TLS, verify rootless mutual TLS from the worker and run all publication checks before committing both additions together. Stop for review on conflicting or missing required evidence. Once current includes the engine, enforce exact service-set equality on recovery as usual.

### Bound cleanup to assets the deployer owns

Use the deployment lock and one private staging location per attempt, including the worker build context. Keep scratch separate from the pending record. Clean disposable scratch on ordinary exits. On the next mutating run reconcile abandoned attempts against the published selection and actual Docker inventory. Reuse valid retry inputs where possible. Never guess ownership from a timestamp or a generic temporary name.

After verification and publication, remove superseded owned host tags, obsolete worker receipts and unreferenced release trees and manifests. Check recorded IDs against tags again before removal. Preserve current and in-use images, shared aliases, all running and stopped container references, live bind sources and any still-needed recovery or bootstrap inputs. For example, a worker-only update may leave the controller using the prior release's recovery script and seccomp file. Retain that tree until the bind changes. Remove a verified owned tag with `docker image rm --no-prune <tag>` and no force. Docker can release its image when the last reference goes away. Never delete by bare ID, remove unrelated aliases, run global prune, delete volumes, clean inside the nested daemon or clear shared build cache.

If interrupted, the current selection determines which generation is protected. Keep remaining cleanup targets until reconciled. For an interrupted tag removal, check the recorded ownership and references before discarding a stale worker receipt. Resolve this before reusing the input key. Absent targets are already clean. A moved tag is a conflict. Retry unfinished cleanup on the next deploy or recover, including an otherwise unchanged deploy. Report skipped or failed cleanup separately. Never roll back a successful publication because deletion failed. Plan and status stay read-only.

## Risks / Trade-offs

- Loss or corruption of persistent storage → the owner provides independent protection. Recover cannot reconstruct missing data.
- A version upgrade writes incompatible state → refuse known incompatible transitions before startup. Require release review for changes whose effects cannot be inferred from Compose.
- A stopped container pins an old image or an older policy bind remains live → retain the dependency and report why. Reclaim it after the reference disappears.
- A data probe cannot establish continuity → withhold publication and retirement, identify the failed check privately and keep the existing recovery path available.

## Migration Plan

1. Remove the disaster recovery and rollback interfaces together with their consumers. Keep shared deployment helpers and update repository guidance and specifications in the same change.
2. Keep both fresh guest paths and add a separate disposable migration guest to `just e2e-full`. Include history in the deployment job checkout. Use the archived source and matching SSH payload builder from pinned commit `8a1f8bef6d8024da9be8dcde75a2b24a24cc3b2d` in isolation with the existing guest transport. Fail if unavailable. Install its managed upstream worker, verify a null predecessor and seed controller and home markers. Use the implementation commit's deployer from then on. Interrupt before selection, recover using the old release inputs, upgrade and repeat. Check identity, markers and stable repeat metadata and starts. Destroy this guest on success or failure. Retain fresh coverage of failure recovery, data continuity, cleanup and cold boot before an owner deployment.
3. Adopt the new lifecycle through an ordinary reviewed deployment. Leave existing backup directories and unknown host files untouched. Before publication use the verified current release for recovery. After publication use a reviewed compatible redeploy for software changes.
