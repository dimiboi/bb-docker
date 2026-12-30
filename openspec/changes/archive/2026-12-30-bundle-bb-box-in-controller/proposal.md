# Proposal

## Why

BB 0.52.1 cannot update a commit-pinned Git plugin in place. Shipping BB Box with the controller gives the owner a reviewed upgrade path while keeping the worker, thread history and personal plugins independent of controller replacement.

## What Changes

- Bundle BB Box 0.7.1 with BB 0.52.1. Use one reviewed upstream commit and archive checksum for the controller plugin and managed worker build.
- Register BB Box once at `path:/opt/bb-box`. Keep its source and dependencies image-owned, give BB temporary space to generate bundles and preserve the existing controller data bind.
- Verify the registered path, running version and exact image provenance. Ignore optional plugin additions, updates and removals. Keep the existing built-in Browser Automation requirement.
- Preview and apply a BB Box upgrade separately from a BB version change. Reuse the forward-only upgrade guard and BB Box’s existing worker rebuild operation. Verify continuity before publication.
- Let local VM tests reuse expensive BuildKit layers by cloning a stopped, pre-deployment Lima base. Run each suite in its own disposable guest and keep both PR suites on fresh guests.
- **BREAKING** Managed deployments require the image path registration. Reject existing Git registrations and incompatible release records without uninstalling anything. The owner will handle the one-time NAS conversion separately.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `worker-lifecycle` — replace live Git source checks with path registration and verified common build provenance.
- `controller-convergence` — define which plugin changes deployment manages and which remain under UI control.
- `release-management` — coordinate controller image and managed worker changes during a BB Box upgrade, including interrupted deployments.
- `vm-verification` — prove registration, upgrade, persistence and recovery in both suites and preserve guest isolation when reusing local build layers.

## Impact

The change touches controller and worker builds, Compose, release metadata, deployment checks, fixtures, tests and operator documentation. It requires no upstream patch, new service, backup system or extra VM suite. It leaves root filesystem hardening and production maintenance outside this change.

Local cache users allocate disk space for a stopped Lima base and refresh it when build inputs change. GitHub Actions explicitly requests cold runs and has no dependency on that base.
