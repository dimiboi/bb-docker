# Proposal

## Why

Commit `a9a3a60` introduced six specifications for an existing deployment. It recorded the requirements without a corresponding OpenSpec change. A maintainer can read the current rules but cannot follow the original adoption as one change or see why its boundaries were chosen.

## What Changes

- Reconstruct the specification adoption as one retrospective change using the written guides at `8dbdd6047ab198744a65b5058337a32310afc6c6`.
- Record the original requirements and scenarios under their existing capability names. Here, `ADDED` describes what entered OpenSpec in that baseline commit. Those requirements are already present in the canonical files.
- Document the decisions behind the capability boundaries and the checks needed before archival. Move details from eight long requirements into scenarios in both the canonical specs and their deltas for strict OpenSpec validation.

## Capabilities

### New Capabilities

The following capabilities were new to OpenSpec at baseline adoption.

- `worker-lifecycle`: Manage worker identity, replacement and interrupted home migration.
- `release-management`: Preview and apply reviewed releases, report drift, recover and roll back.
- `backup-restore`: Capture essential state and restore an exact backup.
- `controller-convergence`: Reconcile shared settings within BB's visibility and conflict limits.
- `security-isolation`: Define provider, browser and development engine trust boundaries.
- `vm-verification`: Describe the intended scope and limits of guest lifecycle checks.

### Modified Capabilities

No runtime behavior changes. The initial editorial revisions covered backup and restore, release management and security isolation. Subsequent review qualified the backup and VM descriptions in both the canonical specs and archived deltas.

## Impact

Only OpenSpec documentation is in scope. Deployment behavior, configuration, CI and runtime state stay unchanged. This record makes no claim that the original implementation followed OpenSpec or that deployment tests passed.
