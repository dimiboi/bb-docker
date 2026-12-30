# Design

## Context

See [the proposal](proposal.md) for the ownership change. Today `scripts/box.py` compares two Git source strings, and `scripts/host.py` rejects a change to the recorded BB Box source. The controller image has no copy of the plugin. The worker build separately downloads the upstream setup files.

A disposable Lima trial with BB 0.52.1 and a reduced worker demonstrated an image change from path-installed BB Box 0.6.1 to 0.7.1. All three bundles changed and the worker reconnected. The registration still showed 0.6.1. A fully prebuilt, read-only plugin failed because BB writes frontend and host bundles on registration and startup. The trial did not exercise the repository's full worker rebuild.

## Goals / Non-Goals

**Goals**

Keep one reviewable source for both builds, one persistent registration and one upgrade path through normal deployment. Preserve the enrollment, home, controller state and optional plugins. Make same-commit redeployment a no-op.

**Non-Goals**

No upstream patches, general plugin manager, hardening of the entire container filesystem, disaster recovery system or automatic conversion of Git installations. Administrative removal and arbitrary host access remain outside the update policy.

## Decisions

### Share one build input

Keep `bb-app` pinned to 0.52.1 in the existing package and lockfile. Add one BB Box record to the controller build context, readable by both builds and the deployer. Its initial values are upstream `https://github.com/ahkohd/bb-box.git`, version `0.7.1`, commit `13c8c97161fb68593b27b8a06bd02baf22eddbe4` and full-commit codeload tarball SHA-256 `eb5f918e32dd214e5b9f7c879e208caa7ef8582216fd7197bb07e5e2f9a1b8de`. Verify the bytes before extraction and check the plugin manifest against the record. Include the record in both image fingerprints and provenance. Even unchanged setup files get a new worker image on a pin change. This avoids a second definition of compatible worker versions.

### Register a stable path

Build locked production dependencies with `npm ci --ignore-scripts --omit=dev --omit=optional`. Keep source and dependencies at `/opt/bb-box` owned by root. Give node a writable tmpfs only at `/opt/bb-box/dist` within that tree. Keep the existing `/home/node` bind for BB's registry, server bundle cache, settings, history and user-installed plugins. Reject mounts that obscure the source or replace dependencies.

For a fresh managed install use `bb plugin install --yes path:/opt/bb-box` once. Allow the normal initial configuration phase, then wait a bounded time for the running plugin. On subsequent starts verify the registered path, live plugin inventory and exact controller image with its recorded pin. A stored version or update offer cannot establish which code is running. Avoid mutating update checks in preview. A Git range would expose a separate updater and leave the existing commit pin stranded. A path plugin has no ordinary UI update offer. Personal plugins remain outside convergence.

### Upgrade through the existing release lifecycle

Record the bundled path and pin with the verified image IDs on every release. A controller-only install with no BB Box registration or worker can update the image without registering the plugin. Refuse a bundled pin change with an unmanaged BB Box installation or worker. Keep first adoption verification-only and separate from upgrades.

Compare the live installation to **current** before comparing current to the candidate. Status and recovery continue to use current. A higher stable BB Box version with unchanged BB may change the controller and corresponding managed worker together. Keep BB version upgrades separate. Reject unrelated service changes, downgrades, conflicting pins and incompatible registrations before mutation.

Extend the existing forward-only controller guard to cover a changed BB Box pin even when the BB version and tag stay the same. Protect images by ID before reusing tags. Recheck identity and idleness after preparation. Save the original continuity observations and prepared identities before the candidate can access persistent state.

After verifying the target controller and running plugin, change only the managed Docker backend's `linux-image` to the prepared worker tag using BB Box's revision check. Preserve unrelated fields. A retry can find the original worker with either the original or already saved target tag. Skip a completed save and rebuild only if the original worker remains. Refuse unrelated managed drift or inconsistent identities. Use the existing guarded rebuild with the same enrollment and volume. Verify runtime and data continuity before publication.

An ordinary controller replacement with both pins unchanged remains recoverable. Whether running or stopped, the replacement must match the exact image in the interrupted attempt. Recovery reapplies current. A matching version string alone cannot authorize an unknown image.

### Reuse build layers in disposable local guests

Preparing Debian alone leaves the controller, worker and engine builds to repeat. Use the trusted commit's Lima template, provisioning scripts and build inputs to warm BuildKit before deployment. Check that the base contains no deployment state, credentials, enrollment or unrelated workloads, then stop it and record its input fingerprint and disk and configuration identity. Never promote a used guest or reuse the persistent inspection VM.

Clone a matching stopped base into an independent writable guest and run the same suite and cleanup as a fresh boot. Use fresh guests for CI, explicit cold runs and missing or stale caches. After clone failure, fall back only if the destination is absent or the runner safely removed a verified independent partial clone. Leave ambiguous destinations for inspection.

## Risks / Trade-offs

- Generated bundles disappear on restart → test fresh generation, effective frontend, server and host code, and cold boot with the real mounts.
- A newer plugin may update persistent state before publication → allow current recovery before replacement is authorized. Afterwards require forward retry or owner review. Preserve both sets of images until publication.
- An older registration can outlive its image → refuse Git or unverifiable deployments early. Report the required separate conversion without changing plugin data.

## Migration Plan

Fresh managed deployments use 0.7.1 directly. Existing verified path deployments use the upgrade above. Controller-only installs keep their opt-out.

For the existing NAS, first establish BB 0.52.1 separately with the prior Git-compatible release if needed. A separate reviewed one-time transition must establish a genuine path-based release and registration with verified identity and data continuity before ordinary path upgrades. The prior image lacks the path. Swapping the image alone or editing a release manifest cannot establish that baseline.

BB rejected an in-place Git-to-path switch in Lima. Removal and re-registration rotated a token and recreated a schedule. The experiment cannot guarantee preservation of real secrets or run history. Keep this operation out of routine deployment and require a separate owner decision on its state effects and return procedure. This proposal authorizes no NAS changes.
