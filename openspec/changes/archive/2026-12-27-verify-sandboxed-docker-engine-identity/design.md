# Design

## Context

The full VM suite runs the ordinary Claude probe after provisioning and again after worker replacement. Today the probe checks for rootless mode. The worker also checks Docker before starting Claude, but both clients could reach the same unintended daemon. The engine health check in `engine/docker-compose.yaml` provides an independent route to the intended daemon.

## Goals / Non-Goals

Use each existing ordinary turn to establish which engine Claude reaches and whether it runs rootless. Preserve the separate certificate checks, sandbox canary, BB relay and Goal tests. Keep the launcher, production settings, deployment checks and fast VM suite unchanged.

## Decisions

1. **Read the reference inside the engine.** On each invocation, `vm/check_claude.py` will use the engine health check's user and explicit Unix socket at `/run/user/1000/docker.sock` inside `bb-engine`. Request only the daemon ID from Docker. A worker context or the VM host's Docker daemon would give the wrong source of truth. Fail before starting Claude if the query fails or the ID is blank.

2. **Use the disposable fixture directory.** Write the trimmed reference as a small data file beside `claude_probe.py` through the existing harness, using stdin. Resolve it relative to the probe. The existing cleanup removes it with the project. This keeps IDs out of prompts and avoids a new setting or changes to the responder protocol.

3. **Compare one sandbox observation.** In the ordinary phase, use a single formatted `docker info` call through the normal launcher to obtain the daemon ID and security options together. Require a nonempty exact ID match after trimming and the rootless security option. Leave the context selection to the launcher. Retain the existing fixed failure responses for Docker and TLS errors. Treat missing or malformed data and mismatches as an engine check failure. Keep raw output private.

4. **Guard the manual Compose example before setup or cleanup.** In `docs/development-engine.md`, explain why the worker can show `dev-engine` while Claude shows `default`. Show two separate steps.

   - On the host, the operator queries the engine socket from decision 1. Stop if the command fails or the trimmed daemon ID is blank. Compute the SHA-256 fingerprint of the trimmed ID without a trailing newline and copy only that fingerprint into a one-use shell variable in the example's subshell.
   - In the sandbox, the example must reject a missing or blank reference and query Docker through the normal launcher without overriding the context. Check the exit status, nonblank ID and rootless security option before hashing the ID the same way. Exit on any failure or fingerprint mismatch **before** `mktemp`, installation of the `EXIT` trap or any Compose command. The trap itself runs `docker compose down`, so even cleanup must wait for a verified target.

## Risks / Trade-offs

- A daemon ID is self-reported. It detects routing mistakes. Certificate verification authenticates the transport, and the existing VM check must still confirm rejection without a client certificate.
- An engine replacement between queries can invalidate the reference. Fail the check and obtain a fresh reference on the next run. Never fall back to a worker-derived ID.
- Reusing the existing failure response keeps the fixture small but gives less detail in the transcript. Focused offline tests will isolate a mismatched ID from connection and rootless failures.
