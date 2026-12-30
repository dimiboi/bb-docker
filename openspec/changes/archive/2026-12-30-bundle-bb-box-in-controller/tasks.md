# Tasks

## 1. Build both images from one pin

- [x] 1.1 Add the reviewed 0.7.1 source record from the design, keep BB at 0.52.1 and include the record in the build contexts and release fingerprints. Test that changing this input affects the controller and worker without invalidating unrelated images.
- [x] 1.2 Use the record in the controller build and `worker/build.sh`. Verify the archive before extraction, check the manifest and expose matching provenance in both images. Add build tests for corrupt input, mismatched version and conflicting provenance.
- [x] 1.3 Install the locked plugin and dependencies at `/opt/bb-box`, add the node-writable dist tmpfs to Compose and check the effective mounts. Test source protection, missing or shadowing mounts and the unchanged home bind. Update `docs/third-party.md` and the storage description in `docs/installation.md`.
- [x] 1.4 Check the 0.7.1 seed against `worker/prepare_build.py`, retain the Claude override and update the pinned setup reference in `docs/agents.md`. Verify both architecture checks still pass.

## 2. Register and verify BB Box

- [x] 2.1 Replace the Git install path in `scripts/box.py` with fresh-only path registration and bounded startup checks. Test initial configuration, controller-only opt-out, verification-only adoption, missing and incompatible registrations and reuse without a second install.
- [x] 2.2 Record the pin and path with the release. Validate the live path, running version and image against the selected release. Cover stale stored versions, disabled plugins and mismatched live versions in plan, status, deployment and recovery tests.
- [x] 2.3 Verify optional plugin changes cause no drift or writes while Browser Automation remains required. Update the README and installation examples to describe UI ownership, fresh path registration and the separate conversion needed for Git installs.

## 3. Coordinate a BB Box upgrade

- [x] 3.1 Preview an isolated BB Box increase with BB unchanged. Test current versus candidate selection, controller-only pin recording without registration and refusal before build for unmanaged installations, combined upgrades, invalid pins, downgrades, same-version source changes and incompatible releases.
- [x] 3.2 Extend the existing upgrade guard across controller replacement, revision-checked `linux-image` update and guarded worker rebuild. Test same-tag image protection, renewed idle and identity checks, target verification before worker mutation and publication only after reconnection and continuity checks.
- [x] 3.3 Interrupt before replacement, before and after configuration save and after rebuild. Verify exact-candidate retry reuses original observations, skips completed writes and rebuilds, preserves unrelated fields and refuses unexpected tags or unrelated managed drift.
- [x] 3.4 Test recovery from an interrupted ordinary replacement with the exact recorded image running or stopped and both pins unchanged. Verify refusal for unknown images and forward upgrades. Check cleanup and current recovery after publication. Document limits and retry steps in `docs/operations.md`.

## 4. Exercise the existing VM suites

- [x] 4.1 Update `vm/worker.sh` to source reduced-worker scripts from the image and replace Git cache assertions in the shared fixture. Cover both suites' path, version, image and tmpfs checks through cold boot in `tests/test_vm.py` and update `docs/vm.md`.
- [x] 4.2 Before engine provisioning in the full guest, check fresh managed 0.7.1 registration, enrollment, mounted home and provider availability. Isolate the subsequent fixture by removing the disposable installation including its worker and owned tags. Reuse build cache without inheriting unverified tags or state.
- [x] 4.3 Exercise a path-based 0.6.1 fixture to 0.7.1 upgrade on BB 0.52.1 in that guest. Check server, frontend and host behavior, absence of a BB Box update offer, optional plugin persistence, enrollment, home, existing thread and upload fixtures, sandbox and engine mTLS. Verify restart and no-op repeat. Keep ordinary partial-apply recovery separate from forward-only upgrade retry.
- [x] 4.4 Confirm `just test`, `git diff --check` and strict OpenSpec validation pass. Verify both existing VM suites pass on the candidate using the normal local or CI run.

## 5. Reuse local Lima build layers

- [x] 5.1 Prepare a stopped base from committed provisioning and build inputs. Check for empty deployment state and demonstrate BuildKit hits for controller, worker and engine in independent writable clones.
- [x] 5.2 Reuse the existing suite runner. Test clone isolation, safe cleanup, failure fallback and explicit cold dispatch for both PR suites. Document preparation, refresh and removal in `docs/vm.md` and link from `AGENTS.md`.

## Verification evidence

The cache tasks were recorded after implementation. Both cold suites passed on `7d6d928`. On `2e94dc6`, two local clones reused build layers, the stopped base remained unchanged and controller deployment and repeat passed. On `a9c06e9`, a focused Lima run verified committed provisioning during checkout edits and both safe clone-failure fallbacks. That run used a Docker readiness check in place of warming images again.

The independent review closed all findings at `cd30c10`. That revision passed 32 focused VM tests, the offline suite (269 tests with five platform skips), lint, strict OpenSpec validation and diff checks. The earlier cold runs cover the unchanged deployment lifecycle. Both PR suites still run from fresh guests.
