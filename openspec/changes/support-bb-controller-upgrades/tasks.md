# Tasks

## 1. Pin and preview the controller upgrade

- [ ] 1.1 Pin bb-app 0.52.1 in the controller package, regenerated lockfile, Dockerfile, shared Compose image, controller check and reduced VM base. Update fixture defaults and version documentation. Extend pin checks to verify agreement and review lockfile integrity changes.
- [ ] 1.2 Teach the host and controller checks to distinguish the reviewed 0.52.0 to 0.52.1 step from fresh install, adoption and unchanged versions. Test the read-only preview and refusal before build for drift, unsupported versions, downgrade, first management and mixed changes. Document eligibility in the operations guide.
- [ ] 1.3 Check current identity and idleness again before replacement and require the exact candidate image and version before writes and publication. Test both managed and controller-only cases, including a wrong version after startup and a direct upgrade from a verified release without new journal fields.

## 2. Retry safely and retire obsolete tags

- [ ] 2.1 Bind the upgrade to the existing comparison before controller replacement. Test ordinary recovery before arming, blocked recovery after arming even offline, pending status and plan, and recovery of the new current after interrupted publication. Replace misleading recovery instructions in diagnostics and docs.
- [ ] 2.2 Reuse the original evidence and image for same-commit retry. Test both running sides of replacement, persistent failure on a missing attachment, no rebuild or restart of an already running candidate, and refusal on inconsistent evidence, stopped controller or different commit. Document forward repair limits.
- [ ] 2.3 Extend owned tag cleanup narrowly to the obsolete controller version and protection tags. Test post-publication removal, interruption between removals, and preservation of moved, shared and referenced images. Explain retention in the operator guide.

## 3. Verify the integrated behavior

- [ ] 3.1 Extend the existing fast guest's replacement check to verify the running BB pin and persistent state. Keep one guest per suite. Check the offline VM driver tests and align the VM guide with the actual coverage.
- [ ] 3.2 Run `just test`, `just lint`, strict OpenSpec validation and `git diff --check`. Verify the upgrade fixture demonstrates unchanged worker, home and engine, continuity before publication, and an idle repeat. Leave both standard VM jobs to PR CI.
