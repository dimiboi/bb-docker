# Design

## Context

`scripts/host.py` currently compares the candidate pin with both the selected release and live BB. Its managed preflight also calls the candidate's `controller.converge` before replacement. Both checks reject a genuine upgrade. The existing release already supplies the source archive, controller image ID, upstream BB Box pin and worker identity needed to upgrade directly.

[BB 0.52.1](https://github.com/get-bb/bb/releases/tag/desktop-v0.52.1) adds [thread timeline tables](https://github.com/get-bb/bb/blob/8b6398322aae9072ed6bb0588a75f37e46856880/packages/db/drizzle/0181_thread_timelines.sql) and [copies AI service selections](https://github.com/get-bb/bb/blob/8b6398322aae9072ed6bb0588a75f37e46856880/packages/db/src/migrate.ts#L1307-L1322). BB owns these changes. A patch version alone gives no downgrade guarantee.

## Goals / Non-Goals

Make one reviewed controller change possible without a preparatory release. Leave worker upgrades, first management, engine activation, incompatible migrations and disaster recovery separate. Keep the current CLI and journal.

## Decisions

1. **Pin one target in Git.** Review migrations before changing the exact stable `bb-app` dependency in `controller/package.json` and regenerating the lockfile. The build, deployed Compose tag and settings checks use that version. A fresh install uses the pin directly. Compare the three numeric components with the verified current release for upgrades, refuse downgrades and keep same-version behavior intact. The journal records the actual transition for retry.
2. **Check the running side.** Verify the selected archive, running image ID and version before building. Recheck identity and idleness after build. Only pass an explicit expected old version to the candidate helper during read-only inspection of old BB. Status and recovery load the selected helper, whose existing signature must still work. Verify the target image and CLI version before writes and publication even without a managed worker. Keep BB Box check-only throughout the upgrade. Refuse bundled service or worker changes and check sign-in, plugin source, enrollment, sandbox, engine, thread associations, history, uploads and storage as before.
3. **Use the existing attempt as the safety boundary.** Before Compose can replace BB, include the version pair and prepared image ID in the comparison bound by `Journal.arm`. Do this for same-version replacements too so offline recovery can identify them. On upgrade include the observed engine volume digest when present, even on a release without `engineVolume`, and recheck it on retry and before publication. The existing binding covers the candidate commit, starting manifest and controller storage. Before arming, normal recovery remains available. After arming an upgrade, block recovery of old BB even offline, before preparing images or starting services. Report pending upgrade in plan and status ahead of generic drift messages. Honor completed publication even if cleanup was interrupted.
4. **Retry forward.** On the same commit reuse the recorded candidate image, tag and original observations. If the verified old controller is still running, finish replacing it. If the exact candidate is running, verify it in place without rebuilding or recreating it. Check the corresponding version on every guard. Refuse conflicting or lost evidence, a different candidate or an unidentifiable controller. A stopped or missing controller during an armed upgrade requires owner attention. Keep this first implementation out of offline candidate reconstruction.
5. **Retire the old version tag.** A versioned Compose tag can keep the old image alive after its protection tag is removed. Record the exact old `bb-controller-local:<version>` tag from the verified release only when it resolves to the recorded ID. Retire that alias and the deployer's own protection tag after publication, accounting for the pair in the shared-tag guard. Preserve changed tags, unrelated aliases, container references and unknown ownership. Reuse pending cleanup for interruption.

### Offline recovery

Check the stopped controller before any recovery preparation. Require its selected image ID or an exact replacement image bound to the same BB version in the original comparison. Refuse a conflicting version tag even when both journal files are absent. A mutable tag or an unbound build record alone cannot authorize recovery. This preserves same-version repairs while preventing a stopped newer BB from being replaced with old software.

### Verification

In the existing fast guest, use the throwaway checkout to seed 0.52.0 with reviewed package metadata and integrity, matching image, version check and reduced worker base. The two pins share dependencies. Keep the same-version partial recovery on that side. Use the real committed 0.52.1 HEAD for the final upgrade in place of the second label change. Keep the queued-work refusal, markers, cleanup interruption and idle repeat. Base the later failing build on HEAD so it reaches the build. The full guest still starts fresh at HEAD. Exercise managed upgrade branches in focused offline fixtures.

## Risks / Trade-offs

- A crash immediately after arming can block recovery even before startup. Retry the same commit from the upgraded deployer. Older checkouts cannot enforce the new rule.
- A broken candidate may require manual forward repair. Retained images cannot undo persistent writes. Never clear the journal, swap release pointers or start an older image to bypass a failed check. External loss of all evidence of a past startup cannot be detected.

## Migration Plan

After review and merge, use the normal target and a quiet window. Run `just plan`, confirm the version step and only BB replacement, then `just deploy` and `just status`. A repeat should be idle. No setup run, manual host edits, data copy or intermediate deployment is required.
