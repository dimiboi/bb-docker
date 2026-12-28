# Tasks

## 1. Remove backup and restore

- [ ] 1.1 Remove the pre-deploy capture in `scripts/host.py`. Preserve idle, authentication, network, storage and identity rechecks across builds and immediately before changes. Replace backup-gate tests in `tests/test_deploy.py` with hidden-queue, changed-identity and no-capture cases, including a fresh install and a metadata-only release.
- [ ] 1.2 Retire backup and restore recipes, arguments and remote dispatch in `justfile`, `scripts/deploy.py` and `scripts/host.py`. Verify CLI rejection before SSH and remote rejection before host mutation in client and deploy tests. Assert a pre-existing backup marker is unchanged.
- [ ] 1.3 Remove capture, retention, image save/load, restore, archive packaging and backup fixtures, including `scripts/archive.py` and `tests/test_backup.py`. Retain shared home, stopped-worker and CLI readiness helpers. Verify the committed SSH payload imports, safe source extraction and offline recovery tests still pass.
- [ ] 1.4 Remove the backup-specific CI step and VM restore excursion while preserving both suites and their non-backup checks. Update README, operations, VM and agent guidance. Verify the four retained operations are documented accurately and no current instructions require repository backups.

## 2. Recover the verified current release

- [ ] 2.1 Remove rollback recipes, CLI dispatch, predecessor selection, link maintenance and old-manifest fallback. Update `AGENTS.md` and operator guidance to cover failed apply recovery and compatible redeploys. Test retired command rejection and a clean update from the existing null-predecessor baseline.
- [ ] 2.2 Protect exact current image identities through mutable Compose builds and guarded worker replacement. Keep the verified source, home, enrollment, engine and policy checks. Test build failure after retagging, stopped-controller source refusal, stopped-worker recovery and refusal of installed BB version transitions and incompatible storage changes before candidate startup.
- [ ] 2.3 Replace the existing adoption-rebuild expectation with verification-only adoption of an exact match. Test refusal before live changes for uncertain provenance, different image or policy, resize, configuration drift and new setting writes. Document the boundary and prove the next managed update can replace the worker.
- [ ] 2.4 Publish only verified current metadata atomically. Preserve setup retry and avoid writes on identical repeats. Test faults before and after selection, same-revision repairs, partial apply followed by `recover`, and a successful retry.
- [ ] 2.5 Replace rollback assertions in both VM paths with current recovery, including deliberate service drift and a partial apply fault. Verify the original box, home and engine return and update VM documentation and CI step names to match.

## 3. Verify thread continuity before publication

- [ ] 3.1 Add bounded, private before-and-after comparisons using supported BB listings and sampled reads. Cover pagination, archived and hidden threads, host and attached-environment lookups, stable events, real uploads, enrolled worker storage and safe path handling. Test empty categories, inaccessible listings, missing files, offline recovery and redacted errors.
- [ ] 3.2 Persist the original comparison privately before live mutation under the deployment lock. Test a process interruption, missing evidence and retry or recovery with a still-missing sample. Verify no new baseline hides loss and that successful verification retires the private comparison.
- [ ] 3.3 Gate publication and image retirement on those checks and existing reconnection and sandbox checks. Document what is sampled. Prove in the full VM that ordinary, hidden and archived synthetic threads survive replacement with readable archived events and matching upload and worker file bytes. Remove a sampled file, prove verification and retry both fail, then reinstate it and verify success without inference.

## 4. Retire deployment artifacts safely

- [ ] 4.1 Use the private pending record for resource ownership before retagging, bind resulting IDs before use and scope worker build scratch to the attempt. Test ordinary exit, abrupt interruption, abandoned build cleanup and retry with valid worker receipts. Confirm a pending first install keeps its setup inputs.
- [ ] 4.2 After verification and publication remove eligible owned tags with `docker image rm --no-prune` and retire obsolete receipts, manifests and release directories. Test moved tags, unrelated parent images, shared aliases, stopped containers, still-mounted policies and interruption between tag and receipt removal. Assert no forced or bare-ID removals, global pruning, nested engine deletion or volume mutation.
- [ ] 4.3 Report cleanup separately in plan and status and retry safe outstanding work during deploy or recover. Document retention reasons. In both VM suites interrupt cleanup and repeat, verifying stable service starts and current metadata, surviving unrelated resources and eventual removal of eligible artifacts.

## 5. Integration checks

- [ ] 5.1 Run `just test`, `just lint`, `git diff --check` and `openspec validate --all --strict`. Resolve failures and verify the deployment client still runs from a clean committed checkout.
- [ ] 5.2 Verify `just e2e` and `just e2e-full` on the implementation commit in disposable guests, including cold boot, failure recovery, data access and no-op redeployment. Record results and guest cleanup.

## Workflow follow-up

- During spec integration retire the empty `backup-restore` capability and reconcile affected capability purposes with the new contract. Validate the resulting canonical specs. Preserve archived change history.
