# Third-party notices

## Moby security profiles

The worker policies are adapted from [Moby AppArmor v0.2.1](https://github.com/moby/profiles/tree/apparmor/v0.2.1) and [Moby seccomp v0.2.3](https://github.com/moby/profiles/tree/seccomp/v0.2.3). Copyright The Moby Authors. Those sources are licensed under the [Apache License 2.0](../LICENSE), the same license as this repository.

- [Worker AppArmor profile](../security/loader/policy) changes the profile name, peer rules and permitted mount operations for nested sandboxes.
- [Worker seccomp profile](../security/seccomp.json) adds selected namespace operations for nested sandboxes.
- [Engine generator](../engine/generate.py) produces further modified profiles for the rootless development daemon.

## Dependencies

[BB](https://getbb.app), [BB Box](https://github.com/ahkohd/bb-box), Docker, Chrome for Testing, OpenSpec, the agent CLIs and external model services are separate projects. Review their terms and licenses before redistributing binaries, images or model weights. The controller and worker builds verify the archive against the same [reviewed upstream source record](../controller/bb-box.json). The controller includes the upstream source, license and production dependencies installed from BB Box's lockfile.
