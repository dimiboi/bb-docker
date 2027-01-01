# Third-party notices

## Moby security profiles

The worker policies are adapted from [Moby AppArmor v0.2.1](https://github.com/moby/profiles/tree/apparmor/v0.2.1) and [Moby seccomp v0.2.3](https://github.com/moby/profiles/tree/seccomp/v0.2.3). Copyright The Moby Authors. Those sources are licensed under the [Apache License 2.0](../LICENSE), the same license as this repository.

- [Worker AppArmor profile](../security/loader/policy) changes the profile name, peer rules and permitted mount operations for nested sandboxes.
- [Worker seccomp profile](../security/seccomp.json) adds selected namespace operations for nested sandboxes.
- [Engine generator](../engine/generate.py) produces further modified profiles for the rootless development daemon.

## GitHub CLI

The controller image installs [GitHub CLI](https://cli.github.com) 2.106.1 at `/usr/local/bin/gh` with [a script](../controller/install-gh.sh) that checks the release archive against a SHA-256 per architecture, taken from the official `gh_2.106.1_checksums.txt`. The pinned BB Box release pins the same version for its worker image in `setup/proxmox-lxc/template/pins.json`, with the same digests. The controller therefore pins the version that the worker has. When a BB Box bump changes that pin, update the script to match. GitHub CLI is licensed under the [MIT License](https://github.com/cli/cli/blob/trunk/LICENSE).

## Dependencies

[BB](https://getbb.app), [BB Box](https://github.com/ahkohd/bb-box), Docker, Chrome for Testing, OpenSpec, the agent CLIs and external model services are separate projects. Review their terms and licenses before redistributing binaries, images or model weights. The controller and worker builds verify the archive against the same [reviewed upstream source record](../controller/bb-box.json). The controller includes the upstream source, license and production dependencies installed from BB Box's lockfile.
