# Design

## Context

`scripts/host.py` currently compares the candidate pin with both the selected release and live BB. Its managed preflight also calls the candidate's `controller.converge` before replacement. Both checks reject a genuine upgrade. The existing release already supplies the source archive, controller image ID, upstream BB Box pin and worker identity needed to upgrade directly.

[BB 0.52.1](https://github.com/get-bb/bb/releases/tag/desktop-v0.52.1) adds [thread timeline tables](https://github.com/get-bb/bb/blob/8b6398322aae9072ed6bb0588a75f37e46856880/packages/db/drizzle/0181_thread_timelines.sql) and [copies AI service selections](https://github.com/get-bb/bb/blob/8b6398322aae9072ed6bb0588a75f37e46856880/packages/db/src/migrate.ts#L1307-L1322). BB owns these changes. A patch version alone gives no downgrade guarantee.

## Goals / Non-Goals

Make one reviewed controller change possible without a preparatory release. Leave worker upgrades, first management, engine activation, incompatible migrations and disaster recovery separate. Keep the current CLI and journal.

## Decisions

1. **Review one forward step.** Keep one supported source and target pair in the deployer, initially 0.52.0 to 0.52.1. Replace it on future upgrades after reviewing upstream changes. Require exact stable numeric pins and increasing numeric order. This avoids trusting any higher version or maintaining a version matrix. A fresh install uses the target directly. Same-version behavior stays intact.
2. **Check the running side.** On a new upgrade verify the selected archive, running image ID and version before building. Recheck identity and idleness after build. Let the candidate helper compare desired settings read-only with an explicit expected current version. Its default and all writes still require the target. Verify the target image and CLI version after startup even without a managed worker. Keep the existing checks for sign-in, plugin source, enrollment, sandbox, engine, thread associations, history, uploads and storage. Refuse to bundle other service or worker changes into the step.
3. **Use the existing attempt as the safety boundary.** Include the version pair and built controller image ID in the original comparison bound by `Journal.arm`, before Compose can replace BB. The existing binding covers the candidate commit, starting manifest and storage. Before arming, normal recovery remains available. After arming, block recovery of old BB even offline, before preparing images or starting services. Report the pending upgrade in plan and status ahead of generic drift messages. Honor completed publication even if journal cleanup was interrupted.
4. **Retry forward.** On the same commit reuse the recorded candidate image, tag and original observations. If the verified old controller is still running, finish replacing it. If the exact candidate is running, verify it in place without rebuilding or recreating it. Check the corresponding version on every guard. Refuse conflicting or lost evidence, a different candidate or an unidentifiable controller. A stopped or missing controller during an armed upgrade requires owner attention. Keep this first implementation out of offline candidate reconstruction.
5. **Retire the old version tag.** A versioned Compose tag can keep the old image alive after its protection tag is removed. Record the exact old `bb-controller-local:<version>` tag from the verified release only when it resolves to the recorded ID. Retire that alias and the deployer's own protection tag after publication, accounting for the pair in the shared-tag guard. Preserve changed tags, unrelated aliases, container references and unknown ownership. Reuse pending cleanup for interruption.

## Risks / Trade-offs

- A crash immediately after arming can block recovery even before startup. Retry the same commit from the upgraded deployer. Older checkouts cannot enforce the new rule.
- A broken candidate may require manual forward repair. Retained images cannot undo persistent writes. Never clear the journal, swap release pointers or start an older image to bypass a failed check.

## Migration Plan

After review and merge, use the normal target and a quiet window. Run `just plan`, confirm the version step and only BB replacement, then `just deploy` and `just status`. A repeat should be idle. No setup run, manual host edits, data copy or intermediate deployment is required. Use the existing CI guests and exercise the transition and its failures offline.
