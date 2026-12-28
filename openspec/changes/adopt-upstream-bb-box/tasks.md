# Tasks

## 1. Align plugin, image and fixture provenance

- [x] 1.1 Pin `scripts/box.py` to the upstream Git origin and full commit in the design. Extend `tests/test_box.py` for fresh setup, exact reuse, ambiguous installs, wrong origin, wrong requested selector and incorrect resolution. Assert incompatible installs trigger no plugin or worker writes.
- [x] 1.2 Update `worker/build.sh` and `worker/Dockerfile` with the reviewed codeload URL, digest and labels. Verify in `tests/test_image.py` that checksum failure prevents extraction and build, and that the successful build carries the reviewed revision, HTTPS preparation and existing Claude seed override.
- [x] 1.3 Align `vm/worker.sh` install and cache paths and the positive restore fixture in `tests/test_backup.py`. Add an offline consistency test comparing plugin origin and SHA, archive URL and digest, Docker labels and VM inputs against the reviewed values. Verify the fast build receives only the two required upstream startup scripts from the plugin cache.
- [x] 1.4 Test a normal update between supported releases with the exact upstream plugin and a mounted worker on its prior image. Verify a read-only preview, guarded replacement, preserved installation, box, enrollment and home, no reinstall or new machine, and an idle repeat.
- [x] 1.5 Exercise recovery and rollback against an incompatible pin with BB reachable and stopped. In `scripts/host.py` defer engine and engine-policy image retags, including preservation tags, until the pin passes. Verify refusal leaves pointers, plugin, normally stopped worker, engine and engine tags unchanged. Only the required controller and loader may be prepared offline. Check refusal reports any changes.
- [x] 1.6 Preserve the narrow `security/recover.sh` boot exception. Verify tests distinguish the exact missing-profile failure after loader readiness from ordinary stops, unrelated failures and ambiguous targets. Check the latter cause no start.
- [x] 1.7 Update `README.md`, `docs/installation.md`, `docs/operations.md`, `docs/agents.md` and `docs/third-party.md`. Document the standard baseline, the two CLI source fields, the cold controller exception, checks on retained images and mounts, and the limits on rollback. Keep one-time preparation of unsupported installations outside the deployment tooling.

## 2. Retire writable-layer home migration

- [x] 2.1 Remove the recipe and action from `justfile`, `scripts/deploy.py` and `scripts/host.py`. Verify `just --list` omits it and tests reject the retired action at both client and host boundaries before deployment operations.
- [x] 2.2 Remove `scripts/migrate.py`, copy and resume flows, migration-only Codex and BB Box branches and dedicated migration tests. Preserve first-adoption refusal on an unfinished copy without parsing or writing receipts. Check deployment tests cover refusal, controller-only operation, explicit adoption and managed recovery without a migration mode.
- [x] 2.3 Compare both Docker installation labels to `bb box install-id --json` before rebuild or managed start. Extend `tests/test_box.py` with agreeing but foreign labels, missing or malformed live ID, wrong box and home labels and mismatched enrollment. Verify no rebuild or start on failure and same-container recovery on a valid match.
- [x] 2.4 Check mount paths and `HostConfig.Tmpfs` by component. Test missing, duplicate, wrong-type, read-only, wrongly named, ancestor and nested mounts, including a nested tmpfs and a volume subpath. Verify a separate named volume cannot qualify a writable-layer home and a sibling path alone is accepted.
- [x] 2.5 Remove only migration-specific archive transformations. Preserve private-file exclusions, SSH packaging, ordinary backup readback and independent worker launcher handling. Move any shared archive assertions out of migration tests and verify hardlinks, ownership, metadata, the narrow archive-bit exception and restore with the backup and client tests.
- [x] 2.6 Remove obsolete commands, resume instructions and links from active guides. Verify unsupported-home guidance preserves original state and points to manual review. Flag the obsolete migration wording in the worker lifecycle purpose for correction when integrating the specification delta.

## 3. Protect restore before changing live state

- [x] 3.1 Record the verified managed release's declared upstream origin and commit in its release metadata. Verify publication tests bind the declaration to the checked release and never advance the current pointer on failure.
- [x] 3.2 In `scripts/host.py` compare both CLI source fields against the validated current declaration immediately before stopping services and bind the observation to the captured current pointer. Test `match`, `mismatch` and `unknown` in `tests/test_backup.py`, including a different candidate, absent declaration, unavailable CLI, changed pointer and predecessor with a different pin. Verify schema-1 checksums cover the observation without raw CLI output.
- [x] 3.3 Require a valid match for the selected current release when restoring a worker through a release. Test missing historical fields, invalid or unbound evidence, mismatch and unknown. Assert refusal before snapshot, service operations, image tagging, pointer changes or data writes. Verify controller-only and no-current paths retain existing behavior.
- [x] 3.4 Test that a verified mixed pre-deploy capture remains usable for preservation and that a verified offline snapshot with unknown compatibility permits restore of an eligible selection. Retain negative integrity and snapshot tests. Verify automatic pruning still counts verified captures by age and protects manual backups and pre-restore snapshots.
- [x] 3.5 Update command output, generated `RESTORE.md` and `docs/operations.md`. Verify restricted captures say manual recovery only and omit ordinary restore instructions. Document keeping independent backups outside rotation, separately protecting excluded linked worktrees, and checking a fresh manual backup for a match after publication.

## 4. Preserve VM coverage without the migration guest

- [x] 4.1 Simplify `vm/run.py`, `vm/worker.sh` and `vm/fixtures/box_config.py` to keep one fast guest with a mounted home. Retain the reduced worker Dockerfile and remove migration-only builds and interruption wrappers. Update `tests/test_vm.py` to verify guest selection, cleanup and fast controller recovery, rollback and cold-boot coverage.
- [x] 4.2 Verify the exact requested and resolved upstream source in both suites, including reuse, and check both worker provenance labels in the full suite. Test that a responsive plugin from another source fails verification.
- [x] 4.3 Move stopped-worker recovery into `full_lifecycle` after engine provisioning. Verify the worker really stops, then check the same container, image, box, machine, named home, persistent marker and mTLS engine access after recovery. Preserve independent image replacement, backup restore, sandbox, rollback and cold-boot assertions. Require the manual backup to show a source match bound to its captured current release before the restore exercise.
- [x] 4.4 Update `docs/vm.md` and suite summaries to match the two lifecycles. Check that no active driver, test or guide requires the removed guest or implies coverage of an in-place source switch.

## 5. Verify integration

- [x] 5.1 Run `just test`, `git diff --check` and `openspec validate adopt-upstream-bb-box --strict`. Resolve failures and confirm active deployment, build and VM code use only the reviewed upstream source.
- [x] 5.2 Exercise `just e2e` and `just e2e-full` against the committed candidate in disposable guests. Record the tested revision, exits and logs. Confirm the upstream pin, repeat deployment stability, recovery and rollback with compatible releases and full-suite backup restore. Keep production operations separate.
