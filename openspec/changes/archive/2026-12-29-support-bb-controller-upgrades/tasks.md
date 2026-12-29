# Tasks

## 1. Pin and preview the controller upgrade

- [x] 1.1 Pin bb-app 0.52.1 in the controller package, regenerated lockfile, Dockerfile, shared Compose image, controller check and reduced VM base. Update fixture defaults and version documentation. Extend pin checks to verify agreement and review lockfile integrity changes.
- [x] 1.2 Teach the host and controller checks to distinguish the reviewed 0.52.0 to 0.52.1 step from fresh install, adoption and unchanged versions. Test the read-only preview and refusal before build for drift, unsupported versions, downgrade, first management and mixed changes. Document eligibility in the operations guide.
- [x] 1.3 Recheck identity and idleness before replacement. Require the candidate image and version before writes and publication, and verify BB Box without applying changes. Test wrong versions after startup and direct upgrade in managed and controller-only cases. Use a selected helper with the actual `8a1f8be` signature for status and pre-arm recovery and exercise the candidate's read-only version override.

## 2. Retry safely and retire obsolete tags

- [x] 2.1 Bind replacement versions and image ID to the existing comparison. Test recovery before upgrade arming, refusal after arming even offline, pending status and plan, and recovery of the new current after publication. Test a stopped newer controller with both records gone, stopped current and a bound same-version replacement. Update recovery diagnostics and docs.
- [x] 2.2 Reuse the original evidence and image for same-commit retry. Test both running sides of replacement, persistent failure on a missing attachment, no rebuild or restart of an already running candidate, and refusal on inconsistent evidence, stopped controller or different commit. Document forward repair limits.
- [x] 2.3 Bind the original engine identity when present. Starting from a manifest without `engineVolume`, verify a changed volume blocks upgrade retry before mutation.
- [x] 2.4 Extend owned tag cleanup narrowly to the obsolete controller version and protection tags. Test post-publication removal, interruption between removals, and preservation of moved, shared and referenced images including stopped setup. Explain retention in the operator guide.

## 3. Verify the integrated behavior

- [x] 3.1 Replace the fast guest's final label change with the pinned source fixture to HEAD upgrade described in the design. Assert both running versions, preserved state and an idle repeat. Keep same-version recovery separate, confirm the later failure reaches the build, and keep full fresh at HEAD. Update offline driver tests and VM guidance.
- [x] 3.2 Run `just test`, `just lint`, strict OpenSpec validation and `git diff --check`. Verify the upgrade fixture demonstrates unchanged worker, home and engine, continuity before publication, and an idle repeat. Leave both standard VM jobs to PR CI.
