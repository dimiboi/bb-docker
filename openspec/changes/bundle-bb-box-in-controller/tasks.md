# Tasks

## 1. Build both images from one pin

- [ ] 1.1 Add the reviewed 0.7.1 source record from the design, keep BB at 0.52.1 and include the record in the build contexts and release fingerprints. Test that changing this input affects the controller and worker without invalidating unrelated images.
- [ ] 1.2 Use the record in the controller build and `worker/build.sh`. Verify the archive before extraction, check the manifest and expose matching provenance in both images. Add build tests for corrupt input, mismatched version and conflicting provenance.
- [ ] 1.3 Install the locked plugin and dependencies at `/opt/bb-box`, add the node-writable dist tmpfs to Compose and check the effective mounts. Test source protection, missing or shadowing mounts and the unchanged home bind. Update `docs/third-party.md` and the storage description in `docs/installation.md`.

## 2. Register and verify BB Box

- [ ] 2.1 Replace the Git install path in `scripts/box.py` with fresh-only path registration and bounded startup checks. Test initial configuration, controller-only opt-out, verification-only adoption, missing and incompatible registrations and reuse without a second install.
- [ ] 2.2 Record the pin and path with the release. Validate the live path, running version and image against the selected release. Cover stale stored versions, disabled plugins and mismatched live versions in plan, status, deployment and recovery tests.
- [ ] 2.3 Verify optional plugin changes cause no drift or writes while Browser Automation remains required. Update the README and installation examples to describe UI ownership, fresh path registration and the separate conversion needed for Git installs.

## 3. Coordinate a BB Box upgrade

- [ ] 3.1 Extend release comparison to preview an isolated BB Box increase with BB unchanged. Test current versus candidate selection, controller-only behavior and refusal of combined upgrades, invalid pins, downgrades, same-version source changes and incompatible release records before build.
- [ ] 3.2 Extend the existing controller upgrade guard across controller replacement and guarded worker rebuild. Test same-tag image protection, renewed idle and identity checks, target verification before worker mutation and publication only after reconnection and continuity checks.
- [ ] 3.3 Exercise interruptions before controller replacement, between replacements and after rebuild. Verify exact-candidate retry reuses original observations, refuses ambiguous state and prevents unsafe recovery even with a stopped newer image. Check post-publication cleanup and current recovery. Document limits and retry steps in `docs/operations.md`.

## 4. Exercise the existing VM suites

- [ ] 4.1 Update `vm/worker.sh` to source reduced-worker scripts from the image and replace Git cache assertions in the shared fixture. Cover both suites' path, version, image and tmpfs checks through cold boot in `tests/test_vm.py` and update `docs/vm.md`.
- [ ] 4.2 Exercise a path-based 0.6.1 fixture to 0.7.1 upgrade on BB 0.52.1 in the full guest. Check server, frontend and host behavior, absence of a BB Box update offer, optional plugin persistence, enrollment, home, existing thread and upload fixtures, sandbox and engine mTLS. Verify restart and no-op repeat. Keep ordinary partial-apply recovery separate from forward-only upgrade retry.
- [ ] 4.3 Confirm `just test`, `git diff --check` and strict OpenSpec validation pass. Verify both existing VM suites pass on the candidate using the normal local or CI run.
