"""Reconcile the deployment's BB Box plugin, configuration and worker."""

from copy import deepcopy
import json
from pathlib import Path
import posixpath
import re
import subprocess
import time
from typing import NamedTuple, Optional

from scripts import box_pin

SOURCE = box_pin.SOURCE
PLUGIN = "bb-box"
WORKER_NAME = "dev-box"
HOME = "/home/box"
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
BOX_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
INSTALL_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def _require(ok, message):
    if not ok:
        raise RuntimeError(message)


def _command(action, *args, timeout=30, payload=None):
    # CLI failures and even Docker inspect stdout can contain private settings.
    try:
        result = subprocess.run(
            args, input=payload, stdin=subprocess.DEVNULL if payload is None else None,
            capture_output=True, encoding="utf-8", timeout=timeout,
        )
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        raise RuntimeError(f"{action} failed to complete") from None
    _require(result.returncode == 0, f"{action} failed (exit {result.returncode})")
    return result.stdout.strip()


def _object(value, action):
    _require(isinstance(value, dict), f"{action} returned an unexpected object")
    return value


def _rows(value, action):
    _require(isinstance(value, list) and all(isinstance(row, dict) for row in value),
             f"{action} returned an unexpected list")
    return value


def _json(raw, action):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise RuntimeError(f"{action} returned invalid JSON") from None


def _bb(action, *args, timeout=30):
    return _json(_command(action, "docker", "exec", "bb", "bb", *args, "--json",
                          timeout=timeout), action)


def plugin_row():
    listed = _object(_bb("Read installed BB plugins", "plugin", "list"), "Plugin list")
    plugins = [row for row in _rows(listed.get("plugins"), "Plugin list")
               if row.get("id") == PLUGIN]
    _require(len(plugins) <= 1, "BB Box plugin identity is ambiguous")
    return plugins[0] if plugins else None


def check_plugin(pin, *, fresh=False):
    """Check the registration and the effective version reported by the live server."""
    _require(box_pin.valid(pin), "Expected the reviewed BB Box source pin")
    for attempt in range(31):
        row = plugin_row()
        if row is None and fresh:
            return "missing"
        _require(row is not None, "Managed BB Box path registration is missing. Review existing plugin state.")
        if row.get("status") != "starting" or row.get("enabled") is not True:
            break
        if attempt < 30:
            time.sleep(2)
    source = _object(_bb("Read BB Box plugin source", "plugin", "source", PLUGIN),
                     "BB Box plugin source")
    _require(row.get("source") == source.get("requested") == source.get("resolved") == SOURCE,
             "Existing BB Box registration differs from the bundled path. Git installations "
             "require a separate owner-reviewed conversion to preserve plugin state.")
    state = row.get("status")
    _require(row.get("enabled") is True and (state == "running" or fresh and state == "needs-configuration"),
             "Bundled BB Box plugin is not running. Check BB plugin status.")
    _require(row.get("version") == pin["version"],
             f"Running BB Box version differs from the expected {pin['version']}")
    return state


def _config_file(src, tag, reserve):
    try:
        raw = (Path(src) / "config" / "box.json").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise RuntimeError("Cannot read config/box.json") from None
    desired = _object(_json(raw, "config/box.json"), "config/box.json")
    backends = _rows(desired.get("backends"), "Managed BB Box backends")
    _require(type(desired.get("schema")) is int and desired["schema"] == 1
             and "revision" not in desired and len(backends) == 1
             and backends[0].get("id") == "docker" and backends[0].get("type") == "docker"
             and backends[0].get("enabled") is True,
             "Expected schema 1 and one enabled docker backend in config/box.json")
    fields = _object(backends[0].get("fields"), "Managed Docker fields")
    _require(fields.get("home-volume") is True and fields.get("privileged") is False,
             "Managed Docker backend requires home-volume and unprivileged workers")
    fields["linux-image"] = tag
    if reserve is not None:
        _require(type(reserve) is int and reserve >= 0, "Invalid BB Box memory reserve")
        fields["reserve-memory-mib"] = reserve
    _desired_size(desired)
    return desired


def _desired_size(desired):
    kinds = _object(desired.get("kinds"), "Managed BB Box kinds")
    linux = _object(kinds.get("linux"), "Managed BB Box linux kind")
    name = linux.get("default")
    presets = _object(linux.get("presets"), "Managed BB Box presets")
    _require(isinstance(name, str) and name, "Managed BB Box needs a default linux preset")
    preset = _object(presets.get(name), "Managed BB Box default preset")
    cores, memory = preset.get("cores"), preset.get("memoryMiB")
    _require(type(cores) is int and cores >= 1
             and type(memory) is int and memory > 0 and memory % 1024 == 0,
             "Managed BB Box preset needs whole-GiB memory and positive cores")
    return cores, memory // 1024


def _overlay(live, managed):
    if not isinstance(live, dict) or not isinstance(managed, dict):
        return deepcopy(managed)
    result = live.copy()
    for key, value in managed.items():
        result[key] = _overlay(live.get(key), value)
    return result


def _read_config():
    live = _object(_bb("Read BB Box configuration", "box", "config", "show"),
                   "BB Box configuration")
    _require(type(live.get("schema")) is int and live["schema"] == 1
             and type(live.get("revision")) is int and live["revision"] >= 0,
             "BB Box configuration has an unsupported schema or revision")
    return live


def _config_draft(live, desired):
    backends = _rows(live.get("backends"), "Live BB Box backends")
    docker = [row for row in backends if row.get("id") == "docker"]
    _require(len(docker) <= 1 and all(row.get("type") == "docker" for row in docker),
             "Managed Docker backend identity is ambiguous")
    merged = _overlay(docker[0] if docker else {}, desired["backends"][0])
    fields = merged["fields"]
    _require(fields.get("host") in (None, "", "unix:///var/run/docker.sock"),
             "Managed Docker backend is configured for a different Docker host")
    draft = _overlay(live, desired)
    draft["backends"] = [merged if row.get("id") == "docker" else row for row in backends]
    if not docker:
        draft["backends"].append(merged)
    return draft


def _apply_config(draft):
    # The plugin reads files on the controller. Keep the revision in the draft
    # so BB Box rejects a save if a UI or CLI call changes the config meanwhile.
    script = """set -eu
umask 077
file=$(mktemp /tmp/bb-box-config.XXXXXXXX)
trap 'rm -f "$file"' EXIT
cat >"$file"
bb box config check "$file" >/dev/null
bb box config apply "$file" --json >/dev/null
"""
    _command("Check and apply revision-guarded BB Box configuration",
             "docker", "exec", "-i", "bb", "sh", "-c", script,
             payload=json.dumps(draft), timeout=120)
    saved = _read_config()
    _require(saved == dict(draft, revision=draft["revision"] + 1),
             "BB Box did not confirm the intended configuration")
    return saved


class _Worker(NamedTuple):
    id: str
    image: str
    install: str
    name: str
    running: bool
    home: Optional[str]
    rebuilt_from: Optional[str]
    seccomp: Optional[dict]


def _without_comments(value):
    if isinstance(value, dict):
        return {key: _without_comments(item) for key, item in value.items() if key != "comment"}
    if isinstance(value, list):
        return [_without_comments(item) for item in value]
    return value


def _docker_seccomp(options):
    profiles = [option.partition("=")[2] for option in options if option.startswith("seccomp=")]
    if len(profiles) != 1:
        return None
    try:
        profile = json.loads(profiles[0])
    except ValueError:
        return None
    return _without_comments(profile) if isinstance(profile, dict) else None


def _mounts_docker_socket(mount):
    for key in ("Source", "Destination"):
        path = posixpath.normpath(mount.get(key) or "")
        if posixpath.basename(path) == "docker.sock":
            return True
        if mount.get("Type") == "bind" and path in ("/", "/var", "/run", "/var/run"):
            return True
    return False


def _mount_path(destination):
    _require(isinstance(destination, str) and destination.startswith("/"),
             "Invalid Docker mount destination")
    return posixpath.normpath("/" + destination.lstrip("/"))


def _overlaps_home(path):
    return path == HOME or path == "/" or HOME.startswith(path + "/") or path.startswith(HOME + "/")


def _check_home_mount_options(host, volume):
    # Docker's mount summary omits the subpath of a structured volume mount.
    configured = host.get("Mounts")
    mounts = [] if configured is None else _rows(configured, "Docker mount options")
    overlapping = [(path, mount) for mount in mounts
                   if _overlaps_home(path := _mount_path(mount.get("Target")))]
    if overlapping:
        path, mount = overlapping[0]
        _require(len(overlapping) == 1 and path == HOME and mount.get("Type") == "volume",
                 "Docker mount options overlap the BB Box home")
        if volume:
            _require(mount.get("Source") == volume and not mount.get("ReadOnly"),
                     "Docker mount options do not match the BB Box home")
        options = mount.get("VolumeOptions")
        if options is not None:
            subpath = _object(options, "Docker volume options").get("Subpath", "")
            _require(isinstance(subpath, str) and all(part in ("", ".") for part in subpath.split("/")),
                     "Worker home uses a subdirectory of its BB Box volume")
    # A volume inherited through VolumesFrom keeps the donor's subpath. Only
    # an explicit matching root mount can establish that it overrides inheritance.
    if volume and host.get("VolumesFrom"):
        _require(bool(overlapping), "Cannot verify the root of an inherited BB Box home. "
                 "Preserve the original worker and its files for manual review.")


def worker_home(item, box_id):
    """Return the verified mount name, or None for a home in the writable layer."""
    host = _object(item.get("HostConfig"), "Docker worker inspect")
    tmpfs = host.get("Tmpfs")
    if tmpfs is not None:
        _require(isinstance(tmpfs, dict)
                 and not any(_overlaps_home(_mount_path(path)) for path in tmpfs),
                 "A temporary filesystem overlaps the BB Box home")
    mounts = [(path, mount) for mount in _rows(item.get("Mounts"), "Docker worker mounts")
              if _overlaps_home(path := _mount_path(mount.get("Destination")))]
    volume = None
    if mounts:
        path, mount = mounts[0]
        _require(len(mounts) == 1 and path == HOME and mount.get("Type") == "volume"
                 and mount.get("Name") == f"bbbox-{box_id}-home" and mount.get("RW") is True,
                 "Worker home is not mounted from its own writable BB Box volume")
        volume = mount["Name"]
    _check_home_mount_options(host, volume)
    return volume


def check_home_storage(volume):
    options = volume.get("Options")
    if options is not None:
        options = _object(options, "Docker home volume options")
        _require(options.get("type") != "tmpfs", "The BB Box home volume uses tmpfs. "
                 "Preserve its files separately while the original worker remains mounted.")


def _worker_ids(box_id=""):
    label = "label=bbbox.box" + (f"={box_id}" if box_id else "")
    return _command("Find Docker BB Box containers", "docker", "ps", "-aq", "--no-trunc",
                    "--filter", label).splitlines()


def _inspect_worker(worker, box_id, apparmor=None):
    _require(isinstance(worker, str) and CONTAINER_ID.fullmatch(worker)
             and isinstance(box_id, str) and BOX_ID.fullmatch(box_id),
             "Invalid BB Box container or box ID")
    _require(_worker_ids(box_id) == [worker], "Expected exactly one container for the BB Box ID")
    action = "Inspect BB Box container"
    rows = _rows(_json(_command(action, "docker", "inspect", worker), action), action)
    _require(len(rows) == 1, "BB Box container inspect is ambiguous")
    row = rows[0]
    config = _object(row.get("Config"), action)
    labels = _object(config.get("Labels"), action)
    running = _object(row.get("State"), action).get("Running")
    image, install, name = row.get("Image"), labels.get("bbbox.install"), labels.get("bbbox.name")
    _require(row.get("Id") == worker and labels.get("bbbox.box") == box_id
             and labels.get("bbbox.backend") == "docker" and labels.get("bbbox.kind") == "linux"
             and isinstance(install, str) and bool(install)
             and isinstance(name, str) and bool(name) and isinstance(running, bool)
             and isinstance(image, str) and IMAGE_ID.fullmatch(image)
             and isinstance(row.get("Name"), str)
             and re.fullmatch(r"/bbbox-" + re.escape(box_id) + r"(?:-[0-9a-f]{8})?", row["Name"]),
             "BB Box container identity could not be verified")
    host = _object(row.get("HostConfig"), action)
    options = host.get("SecurityOpt") or []
    _require(isinstance(options, list) and all(isinstance(option, str) for option in options),
             "Unexpected BB Box Docker security options")
    _require(host.get("Privileged") is False and not host.get("CapAdd")
             and all(host.get(key) != "host" for key in ("NetworkMode", "PidMode", "IpcMode", "UTSMode"))
             and "systempaths=unconfined" not in options,
             "BB Box worker has unsafe Docker privileges")
    _require(not apparmor or row.get("AppArmorProfile") == apparmor,
             "BB Box worker AppArmor profile does not match the deployment")
    mounts = _rows(row.get("Mounts"), action)
    _require(not any(_mounts_docker_socket(mount) for mount in mounts),
             "BB Box worker has a host Docker socket mount")
    home = worker_home(row, box_id)
    return _Worker(worker, image, install, name, running, home, labels.get("bbbox.rebuild-from"),
                   _docker_seccomp(options))


def _home_labels(worker, box_id):
    return {"bbbox.box": box_id, "bbbox.install": worker.install, "bbbox.home": "true"}


def _inspect_home_volume(volume):
    action = "Inspect BB Box home volume"
    rows = _rows(_json(_command(action, "docker", "volume", "inspect", volume), action), action)
    _require(len(rows) == 1 and rows[0].get("Name") == volume,
             "Could not verify the BB Box home volume")
    check_home_storage(rows[0])
    return rows[0]


def _verify_volume(worker, box_id):
    action = "Read BB Box installation ID"
    install = _object(_bb(action, "box", "install-id"), action).get("installId")
    _require(isinstance(install, str) and INSTALL_ID.fullmatch(install),
             "Invalid live BB Box installation ID")
    _require(worker.install == install, "Worker does not belong to the live BB Box installation")
    volume = _inspect_home_volume(worker.home)
    labels = _object(volume.get("Labels"), "BB Box home volume labels")
    _require(all(labels.get(key) == value for key, value in _home_labels(worker, box_id).items()),
             "BB Box home volume ownership labels do not match the worker")


def _box_machines():
    return _rows(_bb("List BB Box machines", "box", "machines"), "BB Box machines")


def _box_size(box_id, name):
    matches = [row for row in _box_machines() if row.get("id") == box_id]
    _require(len(matches) == 1 and matches[0].get("name") == name,
             "Could not match the container to its BB Box machine record")
    size = _object(matches[0].get("sizeNow"), "BB Box machine size")
    cores, memory = size.get("cores"), size.get("memoryGiB")
    _require(type(cores) is int and cores >= 1 and type(memory) is int and memory >= 1,
             "Unexpected BB Box machine size")
    return cores, memory


def _bb_machines():
    return _rows(_bb("List BB machines", "machine", "list"), "BB machines")


def _enrollment(box_id, name, machine_id, *, stopped=False):
    matches = [row for row in _box_machines() if row.get("id") == box_id]
    _require(len(matches) == 1 and matches[0].get("kind") == "linux"
             and matches[0].get("provider") == "Docker" and matches[0].get("name") == name,
             "Could not match the container to its BB Box machine record")
    box = matches[0]
    _require(box.get("state") == ("stopped" if stopped else "ready"),
             "BB Box machine is not in the expected lifecycle state")
    enrol = _object(box.get("enrol"), "BB Box enrollment")
    host_id = enrol.get("hostId")
    _require(not (machine_id and host_id and host_id != machine_id),
             "BB Box machine ID changed")
    _require(enrol.get("state") != "failed", "BB Box machine enrollment failed")
    if enrol.get("state") != "enrolled" or not isinstance(host_id, str) or not host_id:
        return "", False
    machines = [row for row in _bb_machines() if row.get("id") == host_id]
    if not machines:
        _require(not stopped, "Stopped BB Box worker has no matching BB machine record")
        return host_id, False
    # BB allows the machine display name to change independently of the box.
    # The box's enrollment binds it to the stable host ID checked above.
    _require(len(machines) == 1 and machines[0].get("machineProviderId") == PLUGIN,
             "BB machine record does not match the BB Box enrollment")
    return host_id, machines[0].get("status") == "connected"


def _wait_connected(box_id, name, machine_id):
    deadline = time.monotonic() + 120
    while True:
        seen, connected = _enrollment(box_id, name, machine_id)
        machine_id = machine_id or seen
        if connected:
            return machine_id
        remaining = deadline - time.monotonic()
        _require(remaining > 0, "Timed out waiting for the BB Box machine to connect")
        time.sleep(min(2, remaining))


def _existing_machine(original, box_id, machine_id, *, apply):
    if apply and original.running:
        return _wait_connected(box_id, original.name, machine_id)
    seen, connected = _enrollment(box_id, original.name, machine_id,
                                  stopped=not original.running)
    _require(seen and (connected or not original.running),
             "Could not verify the existing BB machine and its connection")
    return seen


def _require_home(worker):
    _require(worker.home, "Worker home is in its container. Preserve the original worker "
             "and independently back up its files for manual review.")


def _check_creation():
    _require(not _worker_ids(), "Found a BB Box container without a selected worker")
    _require(not any(row.get("name") == WORKER_NAME for row in _bb_machines()),
             "A BB machine already uses the managed worker name")


def _check_image(tag, image_id):
    actual = _command("Verify managed worker image tag", "docker", "image", "inspect",
                      "--format", "{{.Id}}", tag)
    _require(actual == image_id, "Managed worker image tag does not resolve to the expected image ID")


def _rebuild(original, box_id, image_id):
    reply = _object(_bb("Rebuild BB Box machine", "box", "machines", "rebuild", box_id,
                        timeout=600), "BB Box rebuild")
    box = _object(reply.get("box"), "BB Box rebuild")
    image = _object(reply.get("image"), "BB Box rebuild")
    _require(reply.get("ok") is True and reply.get("home") is True
             and box.get("id") == box_id and box.get("name") == original.name
             and image.get("from") == original.image and image.get("to") == image_id,
             "BB Box did not confirm the expected rebuild")


def converge(src, tag, image_id, worker, box_id, machine_id, *, apply, reserve=None,
             status=False, recovering=False, expected_seccomp=None,
             actions_out=None, pin=None, fresh=False, upgrade_from=None, before_rebuild=None):
    """Return Docker, BB Box and BB machine IDs. Plan returns the observed IDs."""
    _require(not (apply and status), "BB Box status is check-only")
    _require(isinstance(tag, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]*", tag),
             "Invalid worker image tag")
    _require((image_id is None and not (apply or status))
             or (isinstance(image_id, str) and IMAGE_ID.fullmatch(image_id)),
             "Expected the built worker image ID")
    _require((worker is None and not box_id and not machine_id) or (worker and box_id),
             "Incomplete saved BB Box worker identity")
    _require(not recovering or (worker and machine_id and not status),
             "Recovery requires a recorded BB machine")
    _require(expected_seccomp is None or isinstance(expected_seccomp, dict),
             "Expected a parsed BB Box seccomp policy")
    _require(actions_out is None or isinstance(actions_out, list),
             "Invalid BB Box action output")
    expected_seccomp = _without_comments(expected_seccomp)
    desired = _config_file(src, tag, reserve)
    cores, memory_gib = _desired_size(desired)
    effective_reserve = desired["backends"][0]["fields"].get("reserve-memory-mib")
    print(f"BB Box reserve {effective_reserve} MiB" + (" (host override)" if reserve is not None else ""))
    apparmor = desired["backends"][0]["fields"].get("sandbox-apparmor-profile")
    pin = pin if pin is not None else box_pin.read(Path(src) / box_pin.PIN_FILE)
    plugin = check_plugin(pin, fresh=fresh and not worker)
    original = None
    if worker:
        original = _inspect_worker(worker, box_id, apparmor)
        _require_home(original)
        _require(original.running or recovering, "Managed BB Box worker is stopped")
        _verify_volume(original, box_id)
    else:
        _check_creation()

    live = draft = None
    if plugin in ("running", "needs-configuration"):
        live = _read_config()
        draft = _config_draft(live, desired)
        if original:
            machine_id = _existing_machine(original, box_id, machine_id, apply=apply)
        else:
            _require(not any(row.get("name") == WORKER_NAME for row in _box_machines()),
                     "A BB Box record already uses the managed worker name")
    config_changed = live is None or live != draft
    size_now = _box_size(box_id, original.name) if original else None
    size_changed = original is not None and size_now != (cores, memory_gib)
    seccomp_drift = original and expected_seccomp is not None and original.seccomp != expected_seccomp
    rebuild = bool(original and (seccomp_drift or
                                 (image_id is not None and image_id != original.image)))
    start = bool(original and not original.running)
    if upgrade_from:
        _require(original and not (size_changed or seccomp_drift or start),
                 "BB Box upgrade requires unchanged worker size, policy and runtime")
        if config_changed:
            _require(rebuild and live == _config_draft(live, _config_file(src, upgrade_from, reserve)),
                     "BB Box upgrade found an unexpected tag or managed configuration drift")
    actions = []
    if plugin == "missing":
        actions.append("Register bundled BB Box plugin")
    if config_changed:
        actions.append("Reconcile managed BB Box configuration")
    if plugin == "needs-configuration":
        actions.append("Reload the configured BB Box plugin before first use")
    if size_changed:
        actions.append(f"Resize the BB Box worker to {cores} cores, {memory_gib} GiB memory")
    if not original:
        actions.append("Create the dev-box BB machine")
    elif seccomp_drift:
        actions.append("Rebuild the BB Box worker to apply the expected seccomp policy")
    elif rebuild:
        actions.append("Rebuild the BB Box worker and preserve its home and machine ID")
    elif image_id is None:
        actions.append("Compare the BB Box worker image after the build")
    if start:
        actions.append("Start the BB Box machine")
    if status and actions:
        raise RuntimeError("BB Box drift requires action. " + ". ".join(actions))
    if not apply:
        if actions_out is not None:
            actions_out.extend(actions)
        for action in actions:
            print(f"Would {action[0].lower()}{action[1:]}")
        return worker, box_id, machine_id

    _check_image(tag, image_id)
    if plugin == "missing":
        print(actions[0])
        _bb("Register bundled BB Box plugin", "plugin", "install", "--yes", SOURCE, timeout=180)
        plugin = check_plugin(pin, fresh=True)
        live = _read_config()
        draft = _config_draft(live, desired)
    if not original:
        _require(not any(row.get("name") == WORKER_NAME for row in _box_machines()),
                 "A BB Box record already uses the managed worker name")
    if live != draft:
        print("Apply managed BB Box configuration")
        live = _apply_config(draft)

    if not original:
        plugin = check_plugin(pin, fresh=fresh)
        if plugin == "needs-configuration":
            # BB keeps the setup status until activation even after config apply.
            _check_creation()
            print("Reload the configured BB Box plugin")
            _bb("Reload BB Box plugin", "plugin", "reload", PLUGIN, timeout=120)
            plugin = check_plugin(pin)
        _require(plugin == "running", "Could not verify the configured BB Box plugin")

    if original and size_changed:
        print(f"Resize the BB Box worker to {cores} cores, {memory_gib} GiB memory")
        _command("Resize BB Box machine", "docker", "exec", "bb", "bb", "box", "machines",
                 "resize", box_id, "--cores", str(cores), "--memory-gib", str(memory_gib),
                 timeout=600)
        _require(_box_size(box_id, original.name) == (cores, memory_gib),
                 "BB Box did not resize the worker to the expected size")

    if not original or rebuild:
        _check_image(tag, image_id)
        _require(_read_config() == live, "BB Box configuration changed before changing the worker")

    if not original:
        _check_creation()
        print("Create the dev-box BB machine")
        created = _object(_bb("Create BB Box machine", "box", "machines", "add", "linux",
                              "--on", "docker", "--size", "small", "--name", WORKER_NAME,
                              timeout=600), "BB Box creation")
        box_id, name = created.get("id"), WORKER_NAME
        _require(isinstance(box_id, str) and BOX_ID.fullmatch(box_id)
                 and created.get("name") == name and created.get("state") == "ready",
                 "BB Box did not confirm the new machine")
        _require(_box_size(box_id, name) == (cores, memory_gib),
                 "BB Box did not create the worker with the expected size")
    else:
        name = original.name
        if rebuild:
            if before_rebuild:
                before_rebuild()
                _check_image(tag, image_id)
                _require(_read_config() == live, "BB Box configuration changed before rebuild")
            _require(_inspect_worker(worker, box_id, apparmor) == original,
                     "BB Box container changed before rebuild")
            _verify_volume(original, box_id)
            _existing_machine(original, box_id, machine_id, apply=False)
            print("Rebuild the BB Box worker")
            _rebuild(original, box_id, image_id)

    ids = _worker_ids(box_id)
    _require(len(ids) == 1, "Could not locate one container for the BB Box machine")
    current = _inspect_worker(ids[0], box_id, apparmor)
    _require(current.image == image_id and current.home and current.name == name
             and (not original or current.install == original.install)
             and (not original or current.home == original.home)
             and (not original or (current.id != original.id) == rebuild)
             and (not rebuild or current.rebuilt_from == original.id),
             "Managed BB Box container or its replacement did not match the expected identity")
    _require(expected_seccomp is None or current.seccomp == expected_seccomp,
             "Managed BB Box worker seccomp does not match the deployment")
    _verify_volume(current, box_id)
    if start and not current.running:
        _existing_machine(current, box_id, machine_id, apply=False)
        print("Start the BB Box machine")
        _bb("Start BB Box machine", "box", "start", box_id, "--machine", timeout=600)
        started = _inspect_worker(current.id, box_id, apparmor)
        _require(started == current._replace(running=True),
                 "Managed BB Box worker changed or failed to start")
        current = started
    _require(current.running, "Managed BB Box container is not running")
    _require(_box_size(box_id, name) == (cores, memory_gib),
             "BB Box worker does not have the expected size")
    return current.id, box_id, _wait_connected(box_id, name, machine_id)
