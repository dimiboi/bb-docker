"""Remote half of deploy.py. Runs from a zip application without a host checkout."""

import fcntl
import hashlib
import importlib.util
from importlib.resources import files as package_files
import io
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

from scripts import box as managed_box, box_pin, continuity, controller as required_controller, github_login, lifecycle
from worker import codex_guard

NAMES = {"bb-security": "bb-security", "setup": "bb-setup", "bb": "bb",
         "policy": "bb-engine-policy", "engine": "bb-engine"}
SHA = r"[0-9a-f]{40}"
NETWORK = "bb_default"
SOCKET = "/var/run/docker.sock"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def command(*args, cwd=None, timeout=60, input_bytes=None, env=None):
    # Never relay inspect data, thread details, build logs or interpolated env.
    result = subprocess.run(args, cwd=cwd, env=env, input=input_bytes,
                            stdin=subprocess.DEVNULL if input_bytes is None else None,
                            capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{' '.join(map(str, args[:3]))} failed ({result.returncode})")
    return result.stdout.decode().strip()


def docker(*args, **kwargs):
    return command("docker", *args, **kwargs)


def inspect(name):
    return json.loads(docker("inspect", name))[0]


def idle():
    offset = 0
    seen = set()
    while True:
        rows = json.loads(docker("exec", "bb", "bb", "thread", "list", "--json",
                                 "--include-hidden", "--limit", "200", "--offset", str(offset)))
        require(isinstance(rows, list), "Unexpected thread list")
        for row in rows:
            require(row["status"] in ("idle", "error") and row.get("queuedWork", "none") == "none"
                    and not any(row.get("activity", {}).values()),
                    "Active or queued threads. Wait for an idle controller.")
        if len(rows) < 200:
            return
        require(digest(rows) not in seen, "Repeated thread page")
        seen.add(digest(rows))
        offset += len(rows)


def check_auth():
    auth = docker("exec", "bb", "bb", "access", "require-sign-in", "--json")
    require(json.loads(auth)["requireSignIn"] is True, "Could not confirm required sign-in")


def verify(worker, engine):
    # Retry startup probes only. Never change authentication or worker settings.
    for attempt in range(31):
        try:
            docker("exec", "bb-security", "/entrypoint.sh", "check")
            docker("exec", "bb", "curl", "-fsS", "--max-time", "5",
                   "http://127.0.0.1:38886/health")
            check_auth()
            if worker:
                docker("exec", "-u", "box", worker, "curl", "-fsS", "--max-time", "5",
                       "http://bb.local:38886/health")
            if engine:
                docker("exec", "bb-engine-policy", "/entrypoint.sh", "check")
                if inspect("bb-engine")["State"]["Health"]["Status"] != "healthy":
                    raise RuntimeError("Engine unhealthy")
                info = docker("exec", "-u", "box", worker, "/usr/bin/docker",
                              "--context", "dev-engine", "info", "--format", "{{json .SecurityOptions}}")
                require("rootless" in info, "Expected rootless engine via worker")
            return
        except RuntimeError:
            if attempt == 30:
                raise
            time.sleep(2)


def unpack(path):
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
        for member in archive:
            name = Path(member.name)
            require(not name.is_absolute() and ".." not in name.parts and name.parts
                    and (member.isfile() or member.isdir()), "Unsafe archive member")
            require(name.parts[0] not in ("data", ".git") and name.name not in (".env", ".deploy.env")
                    and name.as_posix() not in ("config/bb.env", "config/engine.env")
                    and name.parts[:2] not in (("engine", "server"), ("engine", "issuer")),
                    "State or private configuration in archive")
            dest = path / name
            if member.isdir():
                dest.mkdir(exist_ok=True, parents=True)
            else:
                dest.parent.mkdir(exist_ok=True, parents=True)
                with dest.open("xb") as out:
                    shutil.copyfileobj(archive.extractfile(member), out)
                dest.chmod(0o755 if member.mode & 0o111 else 0o644)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def files(directory):
    result = {}
    for path in directory.rglob("*"):
        require(not path.is_symlink(), "Symlink in release")
        if not path.is_dir():
            require(path.is_file(), "Unexpected file in release")
            result[str(path.relative_to(directory))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def pointer(root, name):
    link = root / name
    if not link.is_symlink():
        require(not link.exists(), f"Unexpected {name} path")
        return None
    target = os.readlink(link)
    require(re.fullmatch("releases/" + SHA, target) and (root / target).is_dir()
            and not (root / target).is_symlink(), f"Invalid {name} link")
    return Path(target).name


def private(path):
    require(not path.is_symlink() and path.is_file() and not path.stat().st_mode & 0o077,
            f"Expected private regular file {path.name}")


def environment(root):
    # Do not let SSH environment variables override the host's Compose settings.
    for key in list(os.environ):
        if key.startswith(("COMPOSE_", "DOCKER_", "BB_", "ENGINE_", "EXTRA_BLOCKED_")):
            del os.environ[key]
    os.environ.update(DOCKER_HOST="unix://" + SOCKET,
                      BB_DATA_DIR=str(root / "data"), ENGINE_SERVER_DIR=str(root / "engine/server"),
                      DOCKER_SOCKET_GID=str(os.stat(SOCKET).st_gid))
    env = {}
    for project, filename in (("bb", "bb.env"), ("bb-engine", "engine.env")):
        path = root / "config" / filename
        if path.exists() or path.is_symlink():
            private(path)
            env[project] = str(path)
    if "bb" in env:
        selected = re.findall(r"^\s*BB_BOX_ID\s*=(.*)$", Path(env["bb"]).read_text(), re.M)
        if selected:
            box, = selected
            box = box.strip().strip("'\"")
            require(not box or re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", box), "Invalid BB_BOX_ID")
            os.environ["BB_BOX_ID"] = box
    if "bb-engine" in env:
        require(re.search(r"^\s*EXTRA_BLOCKED_CIDRS\s*=", Path(env["bb-engine"]).read_text(), re.M),
                "Set EXTRA_BLOCKED_CIDRS explicitly in engine.env")
        for sub in ("server", "issuer"):
            require(not (root / "engine" / sub).is_symlink(), "Symlink in TLS path")
        for filename in ("server/ca.pem", "server/server.pem", "server/server-key.pem", "issuer/ca.key"):
            key = root / "engine" / filename
            require(key.is_file() and not key.is_symlink(), "Expected existing TLS material")
    return env


def inventory(engine, *, allow_stopped=()):
    names = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
    live = {}
    for service, name in NAMES.items():
        if name not in names:
            continue
        item = inspect(name)
        labels = item["Config"]["Labels"]
        project = "bb-engine" if service in ("policy", "engine") else "bb"
        require(labels.get("com.docker.compose.project") == project
                and labels.get("com.docker.compose.service") == service,
                f"Unexpected owner of {name}")
        if service == "setup":
            require(item["State"]["Status"] == "exited" and item["State"]["ExitCode"] == 0,
                    "Setup still running or failed")
        else:
            require(item["State"]["Running"] or service in allow_stopped
                    and item["State"]["Status"] in ("created", "exited"),
                    f"{name} stopped. Check manually.")
        live[service] = item
    require(engine or not {"policy", "engine"}.intersection(live),
            "Existing engine needs config/engine.env")
    return live


def worker_id(*, allow_stopped=False):
    selected = os.environ.get("BB_BOX_ID")
    label = "label=bbbox.box" + ("=" + selected if selected else "")
    ids = docker("ps", "-aq", "--no-trunc", "--filter", label).splitlines()
    if not selected and not ids:
        return None, ""
    require(len(ids) == 1 and re.fullmatch(r"[a-f0-9]{64}", ids[0]), "Expected exactly one BB Box")
    worker = inspect(ids[0])
    box = worker["Config"]["Labels"]["bbbox.box"]
    require((not selected or box == selected) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", box)
            and re.fullmatch(r"/bbbox-" + box + r"(-[0-9a-f]{8})?", worker["Name"])
            and (worker["State"]["Running"] or allow_stopped
                 and worker["State"]["Status"] in ("created", "exited"))
            and worker["AppArmorProfile"] == "bb-box-nested-v1"
            and not worker["HostConfig"]["Privileged"]
            and NETWORK in worker["NetworkSettings"]["Networks"], "Check worker identity and profile")
    return ids[0], box


def bridge():
    if NETWORK not in docker("network", "ls", "--format", "{{.Name}}").splitlines():
        return None
    net = json.loads(docker("network", "inspect", NETWORK))[0]
    cidr, = [c["Subnet"] for c in net["IPAM"]["Config"] if ":" not in c["Subnet"]]
    require(net["Driver"] == "bridge" and ipaddress.IPv4Network(cidr).prefixlen,
            "Expected one private Docker bridge")
    os.environ["BB_BRIDGE_CIDR"] = cidr
    return net["Id"]


def engine_volume(managed, live, tmp):
    if not managed and "engine" not in live:
        return None
    try:
        docker("volume", "inspect", "bb-engine_data")
    except RuntimeError:
        raise SystemExit("Cannot verify managed volume bb-engine_data. Recover it before deployment.")
    # Prevent Compose creating empty storage if the volume disappears after preflight.
    override = tmp / "volume.json"
    override.write_text(json.dumps({
        "volumes": {"data": {"name": "bb-engine_data", "external": True}}}))
    return override


def check_firewall(src, wanted):
    # Older images baked site ranges into /opt/engine/start. Check applied rules.
    rules = docker("exec", "-e", "XTABLES_LOCKFILE=/tmp/xtables.lock", "-u", "0",
                   "bb-engine", "iptables", "-S")
    start = (src / "engine/engine/start").read_text()
    defaults, = re.findall(r"for net in ([0-9./ ]+) \$EXTRA_BLOCKED_CIDRS;", start)
    blocked = defaults.split() + wanted["EXTRA_BLOCKED_CIDRS"].split()
    established = "-m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT"
    expected = [
        "-P INPUT DROP", "-P FORWARD DROP", "-P OUTPUT DROP",
        "-A INPUT -i lo -j ACCEPT", "-A INPUT " + established,
        f'-A INPUT -s {wanted["BB_BRIDGE_CIDR"]} -p tcp --dport 2376 -j ACCEPT',
        "-A OUTPUT -o lo -j ACCEPT", "-A OUTPUT " + established,
        *(f"-A OUTPUT -d {net} -j REJECT" for net in blocked),
        "-A OUTPUT -p tcp -m multiport --dports 80,443 -j ACCEPT",
        "-A OUTPUT -j REJECT",
    ]

    def normalize(line):
        # iptables -S spells out implicit matches and default reject types.
        return (line.replace(" -p tcp -m tcp --dport ", " -p tcp --dport ")
                .replace("ESTABLISHED,RELATED", "RELATED,ESTABLISHED")
                .replace("/32 ", " ").removesuffix(" --reject-with icmp-port-unreachable"))

    require([normalize(line) for line in rules.splitlines()] == list(map(normalize, expected)),
            "Engine firewall differs. Review ordered rules and default policies.")


def firewall_policy(src, env):
    # Pin the root firewall setup and its inputs even if the container disappears.
    start = (src / "engine/engine/start").read_text().split("exec setpriv", 1)[0]
    rules = [line.strip() for line in start.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    return digest([rules, env["BB_BRIDGE_CIDR"], env["EXTRA_BLOCKED_CIDRS"].split()])


def limit_mismatch(item, service):
    for key, field, scale in (("mem_limit", "Memory", 1), ("cpus", "NanoCpus", 10**9),
                              ("pids_limit", "PidsLimit", 1), ("memswap_limit", "MemorySwap", 1)):
        if key in service and int(float(service[key]) * scale) != item["HostConfig"][field]:
            return key


def security_mismatch(item, model, src):
    expected = model.get("security_opt", [])
    host = item["HostConfig"]
    actual = host.get("SecurityOpt") or []
    # Compose translates systempaths=unconfined into two empty lists. Docker
    # inspect can omit the option itself, so verify the effective settings.
    unconfined = "systempaths=unconfined" in expected
    if unconfined:
        if host.get("MaskedPaths") != [] or host.get("ReadonlyPaths") != []:
            return "system path protections"
        expected = [v for v in expected if v != "systempaths=unconfined"]
        actual = [v for v in actual if v != "systempaths=unconfined"]
    elif not host.get("MaskedPaths") or not host.get("ReadonlyPaths"):
        return "system path protections"

    def options(values):
        return sorted("seccomp" if v.startswith("seccomp=") else v.replace(":", "=", 1)
                      for v in values)

    if options(actual) != options(expected):
        return "security options"
    for value in expected:
        if value.startswith("apparmor=") and item.get("AppArmorProfile") != value.partition("=")[2]:
            return "AppArmor profile"
        if value.startswith("seccomp="):
            # Compose embeds the contents of the engine policy in Docker inspect.
            profile, = [v.partition("=")[2] for v in actual if v.startswith("seccomp=")]
            try:
                applied = seccomp(profile)
            except (ValueError, KeyError, TypeError, AttributeError):
                return "seccomp profile"
            if applied != seccomp((src / "engine/seccomp.json").read_text()):
                return "seccomp profile"


def runtime_mismatch(service, item, model, src):
    host = item["HostConfig"]
    if host.get("Privileged"):
        return "privileged"
    if bool(host.get("ReadonlyRootfs")) != bool(model.get("read_only")):
        return "read-only root filesystem"
    for key, field in (("cap_add", "CapAdd"), ("cap_drop", "CapDrop")):
        actual = {cap.removeprefix("CAP_") for cap in host.get(field) or []}
        if actual != {cap.removeprefix("CAP_") for cap in model.get(key, [])}:
            return key
    ports = sorted((f'{p["target"]}/{p.get("protocol", "tcp")}', p.get("host_ip", ""),
                    str(p["published"])) for p in model.get("ports", []))
    bindings = sorted((port, addr["HostIp"], addr["HostPort"])
                      for port, addresses in (host.get("PortBindings") or {}).items()
                      for addr in addresses)
    if bindings != ports or host.get("PublishAllPorts"):
        return "published ports"
    if sorted(host.get("GroupAdd") or []) != sorted(map(str, model.get("group_add", []))):
        return "supplementary groups"
    devices = sorted((d["PathOnHost"], d["PathInContainer"], d["CgroupPermissions"])
                     for d in host.get("Devices") or [])
    if devices != sorted((d["source"], d["target"], d.get("permissions", "rwm"))
                         for d in model.get("devices", [])):
        return "devices"
    if (host.get("Sysctls") or {}) != model.get("sysctls", {}):
        return "sysctls"
    # None of these host-level overrides are part of the managed stack.
    for field in ("DeviceRequests", "DeviceCgroupRules", "VolumesFrom", "PidMode", "UTSMode",
                  "UsernsMode", "ExtraHosts", "Links"):
        if host.get(field):
            return field
    if host.get("IpcMode") not in (None, "", "private") or host.get("CgroupnsMode") == "host":
        return "namespace sharing"
    network = model.get("network_mode", NETWORK)
    if host.get("NetworkMode") != network or set(item["NetworkSettings"]["Networks"]) != {network}:
        return "network isolation"
    mismatch = security_mismatch(item, model, src)
    if mismatch:
        return mismatch
    if service == "bb":
        env = dict(v.split("=", 1) for v in item["Config"]["Env"])
        if env.get("BB_BOX_ID", "") != model["environment"]["BB_BOX_ID"]:
            return "BB_BOX_ID"
    tmpfs = {value.partition(":")[0]: value.partition(":")[2] for value in model.get("tmpfs", [])}
    if (host.get("Tmpfs") or {}) != tmpfs:
        return "temporary mounts"
    mounts = {m["Destination"]: m for m in item["Mounts"]
              if m["Type"] != "tmpfs" or m["Destination"] not in tmpfs}
    if set(mounts) != {v["target"] for v in model["volumes"]}:
        return "mount destinations"
    for spec in model["volumes"]:
        mount = mounts[spec["target"]]
        if mount["Type"] != spec["type"] or mount["RW"] == spec.get("read_only", False):
            return "mount type or access"
        # These two release-relative files can come from an older identical
        # release. check_state and recovery_matches verify their live contents.
        if spec["target"] in ("/etc/bb-box/seccomp.json", "/etc/bb-box/recover.sh"):
            continue
        if spec["type"] == "volume":
            if mount["Name"] != "bb-engine_data":
                return "data volume"
        elif mount["Source"] != spec["source"]:
            return "bind source"


def seccomp(text):
    profile = json.loads(text)
    for rule in profile["syscalls"]:
        if isinstance(rule.get("comment"), str):
            del rule["comment"]
    return profile


def apparmor(text):
    # Keep directives (especially #include) and inline comments intact.
    return [line for line in text.splitlines() if line.strip() and
            not re.match(r"^\s*#(?!\s*include\b)\s", line)]


def check_engine_policies(current, candidate):
    # A missing container is no reason to skip the migration check.
    for path, parse in (("engine/seccomp.json", seccomp), ("engine/loader/policy", apparmor)):
        require(parse((current / path).read_text()) == parse((candidate / path).read_text()),
                f"Change to {path} requires migration")


def recovery_matches(src):
    # This file is bind-mounted. Neither the image ID nor the release symlink
    # identifies the contents visible inside a controller after a failed update.
    expected = hashlib.sha256((src / "security/recover.sh").read_bytes()).hexdigest()
    actual = docker("exec", "bb", "sha256sum", "/etc/bb-box/recover.sh")
    return actual.split()[0] == expected


def check_box_mounts(service, destinations, tmpfs):
    protected = (PurePosixPath(box_pin.DIRECTORY), PurePosixPath(box_pin.IMAGE_PIN))
    output = box_pin.DIST if service == "bb" else None
    for destination in set(destinations) | (tmpfs.keys() - {output}):
        path = PurePosixPath(destination)
        require(not any(path == p or path in p.parents or p in path.parents for p in protected),
                "A controller mount masks bundled BB Box inputs")
    require(not output or tmpfs.get(output) == box_pin.TMPFS, "Controller requires the reviewed BB Box dist tmpfs")


def check_live_box_mounts(service, item):
    require(item["Config"].get("User") == "node", "Existing controller must run as node")
    check_box_mounts(service, (m["Destination"] for m in item["Mounts"]
                               if service != "bb" or m["Destination"] != box_pin.DIST
                               or m["Type"] != "tmpfs" or not m["RW"]), item["HostConfig"].get("Tmpfs") or {})


def check_box_image(pin):
    require(json.loads(docker("exec", "bb", "cat", box_pin.IMAGE_PIN)) == pin,
            "Controller image BB Box source differs from the reviewed pin")
    try:
        docker("exec", "-u", "node", "bb", "sh", "-ec",
               'test ! -w /opt/bb-box && test -d /opt/bb-box/node_modules && '
               'test ! -w /opt/bb-box/node_modules && test -w /opt/bb-box/dist && '
               'test "$(stat -f -c %T /opt/bb-box/dist)" = tmpfs')
    except RuntimeError:
        raise RuntimeError("Controller BB Box inputs or effective dist permissions differ from the release") from None


def check_worker_pin(image, pin):
    labels = json.loads(docker("image", "inspect", "--format", "{{json .Config.Labels}}", image))
    require(isinstance(labels, dict) and box_pin.worker_labels(pin).items() <= labels.items(),
            "Worker image BB Box provenance differs from the reviewed pin")


def check_state(live, root, src, model, adopting):
    for service in ("setup", "bb", "engine"):
        if service in model:
            mounts = {v["target"]: v for v in model[service]["volumes"]}
            if service == "engine":
                require(mounts["/engine-tls"]["source"] == str(root / "engine/server")
                        and mounts["/engine-tls"]["read_only"]
                        and mounts["/home/rootless/.local/share/docker"]["source"] == "data",
                        "Unexpected engine mounts in release")
            else:
                tmpfs = {v.partition(":")[0]: v.partition(":")[2] for v in model[service].get("tmpfs", [])}
                check_box_mounts(service, mounts, tmpfs)
                require(mounts["/home/node"]["source"] == str(root / "data")
                        and mounts["/home/node"]["type"] == "bind"
                        and not mounts["/home/node"].get("read_only")
                        and not any(p.startswith("/home/node/") for p in mounts),
                        "Unexpected BB home in release")
    for service, item in live.items():
        mounts = {m["Destination"]: m for m in item["Mounts"]}
        if service in ("setup", "bb"):
            check_live_box_mounts(service, item)
            require(mounts["/home/node"]["Source"] == str(root / "data")
                    and mounts["/home/node"]["Type"] == "bind" and mounts["/home/node"]["RW"]
                    and not any(p.startswith("/home/node/") for p in mounts),
                    "Existing BB home differs")
        if service in ("bb", "engine"):
            require(NETWORK in item["NetworkSettings"]["Networks"], "Wrong network")
            actual = dict(v.split("=", 1) for v in item["Config"]["Env"])
            wanted = model[service]["environment"]
            keys = ("BB_APP_URL", "BB_BOX_ID") if service == "bb" else (
                "BB_BRIDGE_CIDR", "EXTRA_BLOCKED_CIDRS")
            if service == "engine":
                if item["State"]["Running"]:
                    check_firewall(src, wanted)
                if not all(key in actual for key in keys):
                    keys = ()
            for key in keys:
                # A missing ID can be repaired by recreating bb (runtime_mismatch).
                if key == "BB_BOX_ID" and not actual.get(key):
                    continue
                require(actual.get(key) == wanted[key], f"Review existing {key} before migration")
        if service == "engine":
            require(mounts["/engine-tls"]["Source"] == str(root / "engine/server")
                    and not mounts["/engine-tls"]["RW"]
                    and mounts["/home/rootless/.local/share/docker"]["Name"] == "bb-engine_data", "Unexpected engine state")
            if adopting:
                require(not security_mismatch(item, model[service], src),
                        "Review existing engine policy before adoption")
        if not item["State"]["Running"]:
            continue  # No exec probes until the retained image is running.
        if service == "bb":
            require(seccomp(docker("exec", "bb", "cat", "/etc/bb-box/seccomp.json"))
                    == seccomp((src / "security/seccomp.json").read_text()),
                    "Worker seccomp change requires migration")
        if service in ("policy", "bb-security"):
            folder = "engine" if service == "policy" else "security"
            require(apparmor(docker("exec", NAMES[service], "cat", "/policy"))
                    == apparmor((src / folder / "loader/policy").read_text()),
                    "AppArmor change requires migration")
        if adopting and service != "setup":
            mismatch = limit_mismatch(item, model[service])
            require(not mismatch, f"Match existing {service} {mismatch} in config before adoption")


def inputs(src, model, *, rendered_at=None, pin_override=None):
    # Ignore the release directory itself and files outside the build/bind inputs.
    tree = files(src)
    if pin_override is not None:
        tree[box_pin.PIN_FILE] = hashlib.sha256(pin_override.read_bytes()).hexdigest()
    prefixes = {"bb": ("Dockerfile", ".dockerignore", "controller/", "scripts/box_pin.py", "entrypoint.sh", "security/recover.sh",
                       "security/check-worker-home.cjs", "security/seccomp.json", "security/browser-clone.json"),
                "bb-security": ("security/loader/",),
                "policy": ("engine/loader/", "security/loader/"), "engine": ("engine/engine/",)}
    result = {}
    for service, paths in prefixes.items():
        if service in model:
            config = [model[service]]
            if service == "bb":
                config.append(model["setup"]["build"])
            result[service] = digest([json.dumps(config, sort_keys=True).replace(str(rendered_at or src), "."),
                                      {p: h for p, h in tree.items() if p.startswith(paths)}])
    return result


def release_module(src, name):
    # Load release-specific helpers from the checked release,
    # including on recovery, without modifying its file inventory.
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, src / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def worker_options(env, src, default):
    text = Path(env["bb"]).read_text() if "bb" in env else ""
    def setting(key, default):
        values = re.findall(r"^\s*" + key + r"\s*=([^\n]*)$", text, re.M)
        require(len(values) <= 1, f"Duplicate {key}")
        return values[0].strip() if values else default

    mode = setting("BB_MANAGE_WORKER", "1" if default and (src / "config/box.json").is_file() else "0")
    reserve = setting("BB_WORKER_RESERVE_MIB", None)
    require(mode in ("0", "1"), "Set BB_MANAGE_WORKER to 0 or 1")
    require(reserve is None or reserve.isdecimal(), "Invalid BB_WORKER_RESERVE_MIB")
    return mode == "1", int(reserve) if reserve else None


def browser_profile(src):
    policy = seccomp((src / "security/seccomp.json").read_text())
    for flags in json.loads((src / "security/browser-clone.json").read_text()):
        policy["syscalls"].append(dict(names=["clone"], action="SCMP_ACT_ALLOW",
                                       args=[dict(index=0, value=flags, op="SCMP_CMP_EQ")]))
    return policy


def worker_inputs(src, *, pin_override=None):
    paths = ("worker/", "engine/docker", "security/bb-cli/", "security/codex-policy/",
             "security/claude-policy/", box_pin.PIN_FILE, "scripts/box_pin.py")
    tree = {p: h for p, h in files(src).items() if p.startswith(paths) and p != "worker/check.sh"}
    if pin_override is not None:
        tree[box_pin.PIN_FILE] = hashlib.sha256(pin_override.read_bytes()).hexdigest()
    return digest(tree)


def image_id(tag):
    value = docker("image", "inspect", "--format", "{{.Id}}", tag)
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", value), "Expected a worker image ID")
    return value


def worker_image(releases, key, machine):
    # A build can outlive a failed apply. Keep its exact ID for a
    # retry or a later return to these inputs, even if the build cache is gone.
    path = releases / ("worker-" + key + ".id")
    image = None
    if path.exists() or path.is_symlink():
        private(path)
        image = path.read_text()
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "Invalid recorded worker image")
    return dict(inputs=key, tag="bb-deploy/worker:" + key, image=image, machine=machine)


CODEX_POLICY = "security/codex-policy/requirements.toml"


def codex_target(src):
    raw = (src / CODEX_POLICY).read_bytes()
    names = codex_guard.endpoints(raw)
    url = json.loads((src / "config/controller.json").read_bytes())["generalSettings"]["machineServerUrl"]
    # BB Box uses JavaScript URL.host, which strips default ports and
    # normalizes numeric addresses. Accept canonical hostnames and IPv4.
    match = re.fullmatch(r"(https?)://([a-z0-9][a-z0-9.-]*):([1-9][0-9]{0,4})", url)
    require(match and int(match[3]) <= 65535 and match[3] != {"http": "80", "https": "443"}[match[1]],
            "Expected a canonical BB machine URL with an explicit non-default port")
    hostname = match[2]
    if re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", hostname.rstrip(".").split(".")[-1]):
        require(str(ipaddress.IPv4Address(hostname)) == hostname, "Expected canonical BB IPv4 address")
    endpoint = f"{hostname}-{match[3]}"
    require(endpoint in names, "Missing exact Codex deny_read entry for machineServerUrl")
    require(names.issuperset(codex_guard.BOOTSTRAP_HOMES),
            "Missing Codex denial for a BB bootstrap home")
    return dict(names=names, endpoint=endpoint, policy=hashlib.sha256(raw).hexdigest())


def stopped_codex_policy(worker, item):
    policy = PurePosixPath(codex_guard.POLICY)
    mounts = [m["Destination"] for m in item["Mounts"]]
    mounts.extend(item.get("HostConfig", {}).get("Tmpfs") or {})
    require(not any(PurePosixPath(m) in (policy, *policy.parents) for m in mounts),
            "Cannot verify Codex policy under a stopped worker mount")
    # Copy the exact path without following its final symlink or extracting files.
    result = subprocess.run(["docker", "cp", f"{worker}:{policy}", "-"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=60, check=True)
    with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:") as archive:
        member = archive.next()
        require(member is not None and member.name == policy.name and member.isfile()
                and member.uid == 0 and not member.mode & 0o022 and member.mode & 0o004,
                "Unsafe installed Codex policy on stopped worker")
        with archive.extractfile(member) as contents:
            digest = hashlib.file_digest(contents, "sha256").hexdigest()
        require(archive.next() is None, "Unexpected stopped worker policy archive")
        return digest


def codex_inventory(worker, box, *, replacement_image=None):
    item = inspect(worker)
    require(not any(value.startswith("BB_DATA_DIR=") for value in item.get("Config", {}).get("Env", [])),
            "Managed BB enrollment requires the default machine directory")
    try:
        # Stream the reviewed file even when inspecting a pre-guard worker.
        probe = package_files("worker").joinpath("codex_guard.py").read_bytes()
        if item["State"]["Running"]:
            return json.loads(docker("exec", "-i", "-u", "box", worker, "/usr/bin/python3",
                                     "-I", "-", "inspect", input_bytes=probe))

        _require_stopped(item, "worker")
        replacing = bool(replacement_image and item["Image"] != replacement_image)
        # Controller startup can independently retry this specific AppArmor failure.
        error = item["State"].get("Error", "")
        replacing = replacing and not ("unable to apply apparmor profile" in error
                                       and "no such file or directory" in error)
        installed = None if replacing else stopped_codex_policy(worker, item)
        volume = f"bbbox-{box}-home"
        docker("volume", "inspect", volume, "--format", "{{.Name}}")
        live = json.loads(docker(
            "run", "-i", "--rm", "--pull", "never", "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--user", "box", "--mount",
            f"type=volume,source={volume},target=/home/box,volume-nocopy,readonly",
            "--entrypoint", "/usr/bin/python3", item["Image"], "-I", "-", "inspect", input_bytes=probe))
        return dict(homes=live["homes"], locked=live["locked"], policy=installed,
                    stopped_action="replace" if replacing else "reuse")
    except (OSError, RuntimeError, ValueError, tarfile.TarError, subprocess.SubprocessError):
        raise SystemExit("Cannot verify Codex policy or BB machine homes. Check aliases and set-aside identities.") from None


def check_codex(target, worker, box, *, final=False, prior=None, replacement_image=None):
    if not worker:
        require(not final, "Missing managed worker")
        return
    live = codex_inventory(worker, box, replacement_image=replacement_image)
    homes = live["homes"]
    require(not homes.keys() - target["names"], "Missing exact Codex denial for an existing BB machine home")
    stopped_action = live.get("stopped_action")
    if stopped_action != "replace" and live["policy"] != target["policy"]:
        print("Installed Codex policy differs from target release", flush=True)
        require(not final and stopped_action != "reuse", "Codex policy drift on managed worker")
        if prior:
            require(live["policy"] == prior["policy"] and prior["policy"] != target["policy"],
                    "Installed Codex policy differs from the deployed release")
            require(target["endpoint"] in prior["names"],
                    "Deploy exact Codex enrollment coverage before changing machineServerUrl")
    if final or prior:
        require(homes.get(target["endpoint"]), "Missing configured BB machine credential")
    if final or prior and live["policy"] == target["policy"]:
        require(live["locked"], "BB enrollment directory is writable or missing")


def provider_version(worker, tool):
    # These update independently in the home. Only relay known version formats.
    try:
        output = docker("exec", "-u", "box", worker, "sh", "-c",
                        'PATH="$HOME/.local/bin:$HOME/.npm-global/bin:$PATH" exec "$1" --version',
                        "sh", tool, timeout=10)
    except (RuntimeError, subprocess.TimeoutExpired, UnicodeError):
        return "unavailable"
    match = re.fullmatch(r"(?:codex-cli )?([0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6})(?: \(Claude Code\))?", output)
    return match[1] if match else "unavailable"


def _release_metadata(releases, revision):
    path = releases / (revision + ".json")
    private(path)
    record = json.loads(path.read_text())
    require(record["archive"] == digest(files(releases / revision)), "Stored release has changed")
    return record


def _release_pin(src, record):
    pin = record.get("bbBoxSource")
    require(box_pin.valid(pin) and record.get("bbBoxPath") == box_pin.SOURCE,
            "Current release lacks verified bundled BB Box provenance. Establish a path-based release separately.")
    require(pin == box_pin.read(src / box_pin.PIN_FILE), "Recorded BB Box pin differs from its release source")
    return pin


def version(src):
    declared = json.loads((src / "controller/package.json").read_text())["dependencies"]["bb-app"]
    require(isinstance(declared, str) and re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", declared),
            "Invalid BB version declaration")
    return declared


ENGINE = ("policy", "engine")


def engine_identity():
    volume = _volume_metadata("bb-engine_data")
    if volume is None:
        return None
    labels = volume.get("Labels") or {}
    require(volume["Driver"] == "local" and not volume.get("Options") and volume.get("CreatedAt")
            and labels.get("com.docker.compose.project") == "bb-engine"
            and labels.get("com.docker.compose.volume") == "data",
            "Cannot verify ownership of engine storage")
    return digest(volume)


def activation_binding(root, network, worker, firewall, wanted):
    host = digest([network, firewall, files(root / "engine/server"), files(root / "config"),
                   [wanted[s] for s in ENGINE], "bb-engine_data"])
    if not worker:
        return dict(host=host)
    client = docker("exec", "-u", "box", worker, "/usr/bin/docker", "context", "inspect", "dev-engine",
                    "--format", "{{.Storage.TLSPath}}")
    require(re.fullmatch("/home/box/.docker/contexts/tls/[0-9a-f]{64}", client),
            "Cannot verify engine client context")
    fingerprint = docker("exec", "-u", "box", worker, "sha256sum",
                         client + "/docker/ca.pem", client + "/docker/cert.pem")
    return dict(host=host, client=digest(fingerprint))


def check_activation(activation, binding, live, volume, *, defer_client=False):
    expected = activation["binding"]
    if defer_client:
        require(isinstance(expected, dict) and expected.get("client"), "Missing engine client binding")
        expected = dict(host=expected["host"])
    require(expected == binding and activation.get("volume") == volume,
            "Engine activation settings or storage changed. Stop for operator review.")
    for s in ENGINE:
        image = activation["images"][s]
        require(image_id(activation["tags"][s]) == image, "Pending engine tag changed")
        observed = activation["containers"].get(s)
        if s in live:
            require(volume and live[s]["Image"] == image and
                    (live[s]["Id"] == observed or not observed and activation.get("creating") == s),
                    "Unexpected engine activation identity")
        else:
            require(not observed, "Pending engine container disappeared")


def deploy(root, action, sha, tmp):
    releases = root / "releases"
    current = pointer(root, "current")
    old = _release_metadata(releases, current) if current else {}
    journal = lifecycle.Journal(root, current, old)
    print(f"current {current or '-'}", flush=True)
    retry = journal.replacement if journal.upgrading else None
    if retry:
        require(action in ("plan", "deploy"),
                "BB or BB Box upgrade pending. Recovery is unsafe. Retry the same deployment.")
        require(sha == journal.data["candidate"], "Pending controller upgrade requires the same commit")
    env = environment(root)
    engine = "bb-engine" in env
    managed_engine = "engine" in old.get("images", {})
    require(managed_engine == ("policy" in old.get("images", {})), "Incomplete current engine service set")
    activation = journal.data.get("activation")
    require(not activation or journal.active and engine, "Pending engine activation needs configuration")
    activating = bool(current and engine and not managed_engine)
    require(not managed_engine or engine, "Managed engine needs config/engine.env")
    docker("compose", "version")
    restoring = action == "recover" and bool(current)
    require(action != "recover" or current, "No verified current release")
    setup_record = releases / "setup.json"
    starting = not current and action in ("plan", "deploy") and setup_record.exists()
    stopped = NAMES if restoring or starting else ()
    if activating and activation and action in ("plan", "deploy"):
        stopped = ENGINE
    live = inventory(engine, allow_stopped=stopped)
    volume = engine_volume(managed_engine, live, tmp)
    storage_id = engine_identity() if engine else None
    if retry:
        require(retry.get("engineVolume") == storage_id, "Original BB upgrade engine volume changed")
    if managed_engine:
        require(storage_id and old.get("engineVolume", storage_id) == storage_id,
                "Managed engine storage changed")
    if activation and activation.get("provisioning") and not activation.get("volume") and storage_id:
        require(_volume_metadata("bb-engine_data")["Labels"].get("bb-deploy.attempt")
                == journal.data["attempt"], "Unexpected engine volume after interruption")
        activation["volume"] = storage_id
    if activating and not activation:
        require(not set(ENGINE).intersection(live) and not storage_id,
                "Engine resources lack matching activation evidence. Stop for operator review.")
    allow_stopped = restoring and bool(old.get("worker"))
    worker, box = worker_id(allow_stopped=allow_stopped)
    original = journal.data.get("comparison", {})
    if original:
        install = original.get("install")
        require(not install or worker and inspect(worker)["Config"]["Labels"]["bbbox.install"] == install,
                "Interrupted deployment belongs to another installation. Stop for operator review.")
        require(original.get("box", box) == box, "Interrupted adoption belongs to another box")
    network = bridge()
    offline = "bb" in live and not live["bb"]["State"]["Running"]
    fresh = "bb" not in live or (starting and offline)
    resume = fresh and "setup" in live
    if fresh:
        require(not current and not worker and not engine and
                (starting if resume else not any((root / "data").iterdir())),
                "Existing state without controller. Recover manually.")
        if resume:
            private(setup_record)
            require(json.loads(setup_record.read_text()) == dict(revision=sha, image=live["setup"]["Image"])
                    and any((root / "data").iterdir()), "Setup does not match this release")
            print("Resume after successful setup")
    else:
        require(network and "bb-security" in live, "Missing controller network or loader")
        if starting:
            private(setup_record)
            require("setup" in live and json.loads(setup_record.read_text()) ==
                    dict(revision=sha, image=live["setup"]["Image"]) and any((root / "data").iterdir()),
                    "Setup does not match this release")
    require(not engine or worker, "Enable the engine after worker provisioning")
    require(not old or old["network"] == network, "Controller network changed")
    require(not old.get("box") or old["box"] == box, "Worker identity changed")
    status = action == "status"
    if status:
        print("services:", *live, "worker:", "present" if worker else "absent")
        if not current:
            if not fresh:
                verify(worker, engine)
            print("No recorded release")
            return
        for service in sorted(set(old["images"]) | (live.keys() - {"setup"} - (set(ENGINE) if activating else set()))):
            require(live.get(service, {}).get("Image") == old["images"].get(service),
                    f"{service} image differs from current release")
        require(recovery_matches(releases / current), "Recovery script differs from current release")

    require(status or shutil.disk_usage(root).free >= 2 * 1024**3, "Need 2 GiB free on deployment volume")
    selected = restoring or status
    if selected:
        sha = current
    target = releases / sha
    require(not target.is_symlink() and not target.with_suffix(".json").is_symlink(),
            "Unsafe release path")
    src = target if selected else tmp / "source"
    if selected:
        saved = old
    else:
        src.mkdir()
        unpack(src)
        # Keep release contents independent of a later engine opt-in at the same SHA.
        if engine or (src / "engine/generate.py").is_file():
            command(sys.executable, "-I", "generate.py", cwd=src / "engine")
        if target.exists():
            require(files(target) == files(src), "Existing release differs from archive")
    candidate_version = version(src)
    os.environ["BB_CONTROLLER_VERSION"] = candidate_version
    source_version = version(releases / current) if current else candidate_version
    pin = box_pin.read(src / box_pin.PIN_FILE)
    previous_pin = _release_pin(releases / current, old) if current else pin
    box_upgrade = previous_pin != pin
    bb_upgrade = source_version != candidate_version
    upgrade = bb_upgrade or box_upgrade
    kind = "BB Box" if box_upgrade else "BB"
    require(not (bb_upgrade and box_upgrade), "Separate BB and bundled BB Box upgrades")
    if box_upgrade:
        require(tuple(map(int, previous_pin["version"].split("."))) < tuple(map(int, pin["version"].split(".")))
                and previous_pin["commit"] != pin["commit"] and previous_pin["sha256"] != pin["sha256"],
                "BB Box upgrade requires a higher stable version and a new reviewed source. Downgrades and repins are refused.")
        require(all((src / path).read_bytes() == (releases / current / path).read_bytes()
                    for path in ("config/box.json", "config/controller.json", "config/worker-agents.md")),
                "Separate managed settings changes from the BB Box upgrade")
        print(f"BB Box upgrade {previous_pin['version']} ({previous_pin['commit']}) -> "
              f"{pin['version']} ({pin['commit']})", flush=True)
    on_source = upgrade
    pins = dict(source=source_version, target=candidate_version, sourceBox=previous_pin, targetBox=pin)
    if retry:
        require(upgrade and pins.items() <= retry.items(), "Pending upgrade pin evidence differs")
        on_source = live["bb"]["Image"] == old["images"]["bb"]
    if upgrade:
        require(not bb_upgrade or tuple(map(int, source_version.split("."))) < tuple(map(int, candidate_version.split("."))),
                "BB version downgrade refused. Review the pinned controller package.")
        require(not activating and (not journal.active or journal.completed or retry) and box == old["box"],
                "Upgrade requires a settled release with unchanged worker and engine")
        if retry and not on_source:
            require(live["bb"]["Image"] == retry["image"], "Unexpected running BB upgrade image")
        else:
            require(live["bb"]["Image"] == old["images"]["bb"], "Running BB image differs from current")
        require(not retry or not on_source or live["bb"]["Id"] == retry["controller"],
                "Original controller changed during pending upgrade")
        if bb_upgrade:
            print(f"BB upgrade {source_version} -> {candidate_version}", flush=True)
    elif current:
        item = live["bb"]
        tag = item.get("Config", {}).get("Image", "")
        replacement = journal.replacement
        same_pins = replacement and pins.items() <= replacement.items() and replacement["image"] == item["Image"]
        require((item["Image"] == old["images"]["bb"] or same_pins)
                and (not restoring or not offline or not tag.startswith("bb-controller-local:")
                     or tag == "bb-controller-local:" + source_version),
                "BB image or pins unverified. Stop for owner review.")
    if not fresh and not offline:
        running_version = source_version if on_source else candidate_version
        require(docker("exec", "bb", "bb", "--version") == running_version,
                "Installed BB version differs from the expected release")
    prior = old.get("worker")
    # A partial first install may already have started the controller.
    pending = releases / "worker-bootstrap"
    if pending.exists() or pending.is_symlink():
        private(pending)
        require(pending.read_bytes() == b"managed\n", "Unknown worker bootstrap marker")
    bootstrap = not current and (fresh or pending.exists())
    managed, reserve = worker_options(env, src, bootstrap or bool(prior))
    if selected:
        managed = managed and bool(prior)
    if not managed and (src / "config/box.json").exists():
        print("Worker unmanaged. Explicitly enable BB_MANAGE_WORKER=1 to adopt.")
    require(not prior or managed, "Refusing to abandon a managed worker")
    adopting = managed and not bootstrap and not prior and not selected
    require(not (upgrade and adopting), f"Separate first worker management from {kind} upgrade")
    require(not adopting or worker, "First adoption requires an existing connected worker")
    # Current has no managed enrollment during first adoption. Its recovery
    # must still verify the original machine before retiring the comparison.
    adoption_machine = original.get("machine", "")
    if adoption_machine and not managed and not offline:
        managed_box._existing_machine(managed_box._inspect_worker(worker, box), box,
                                      adoption_machine, apply=False)
    controller_changed = False
    box_actions = []
    worker_transition = None

    def check_unmanaged_upgrade():
        if box_upgrade and not prior:
            require(not worker and not managed_box.plugin_row(),
                    "BB Box upgrade requires a controller-only release without a BB Box registration or worker")

    def upgrade_worker():
        actual = managed_box._inspect_worker(worker, box)
        managed_box._require_home(actual)
        volume = digest(managed_box._inspect_home_volume(actual.home))
        identity = dict(box=box, install=actual.install, home=actual.home, volume=volume,
                        name=actual.name, machine=state["machine"])
        if not retry:
            require(actual.image == prior["image"], "Managed worker image differs from current")
            return dict(identity, container=worker, source=prior["image"], sourceTag=prior["tag"],
                        target=state["image"], targetTag=state["tag"])
        evidence = retry.get("worker", {})
        require(identity.items() <= evidence.items() and evidence["source"] == prior["image"]
                and evidence["sourceTag"] == prior["tag"] and evidence["target"] == state["image"]
                and evidence["targetTag"] == state["tag"], "Pending BB Box upgrade worker evidence changed")
        original_worker = worker == evidence["container"] and actual.image == prior["image"]
        rebuilt = (not on_source and worker != evidence["container"] and actual.image == state["image"]
                   and actual.rebuilt_from == evidence["container"])
        require(original_worker or rebuilt, "Unexpected worker during pending BB Box upgrade")
        return evidence

    def check_controller():
        nonlocal controller_changed, box_actions
        if not managed:
            controller_changed = required_controller.converge_browser(status=status or box_upgrade)
            return
        observed_pin = previous_pin if on_source else pin
        target_state = prior if box_upgrade and on_source else state
        transition = {"upgrade_from": prior["tag"]} if box_upgrade and not on_source else {}
        if worker_transition and worker != worker_transition["container"]:
            managed_box.check_plugin(observed_pin)
            managed_box._wait_connected(box, worker_transition["name"], state["machine"])
        box_actions = []
        _, _, state["machine"] = managed_box.converge(
            src, target_state["tag"], target_state["image"], worker, box, state["machine"],
            apply=False, reserve=reserve, status=status, pin=observed_pin, recovering=recovering,
            fresh=bootstrap, expected_seccomp=expected_policy, actions_out=box_actions, **transition)
        require(not upgrade or transition or not box_actions, f"Separate BB Box changes from {kind} upgrade")
        preview = {"expected_version": source_version} if bb_upgrade and on_source else {}
        controller_changed = controller.converge(src, machine_id=state["machine"], status=status, **preview)
        require(not box_upgrade or not controller_changed, "Separate controller settings drift from BB Box upgrade")
        if adopting:
            require(not controller_changed and (not box_actions or
                    not state["image"] and box_actions == ["Compare the BB Box worker image after the build"]),
                    "First adoption requires an exact match. Resolve worker and settings drift separately.")

    def apply_browser():
        if required_controller.converge_browser(status=box_upgrade):
            idle()
            required_controller.converge_browser(apply=True)

    if managed:
        if prior and prior.get("install"):
            require(inspect(worker)["Config"]["Labels"]["bbbox.install"] == prior["install"],
                    "Installed worker ownership changed")
        if prior:
            require(worker and prior["machine"] and image_id(prior["tag"]) == prior["image"],
                    "Required worker identity or image tag drifted")
            check_worker_pin(prior["image"], previous_pin)
        if worker and offline and not fresh:
            _worker_home(inspect(worker), box)
        if not prior and worker:
            receipt = root / "migrations" / box / "receipt.json"
            require(not (receipt.exists() or receipt.is_symlink()),
                    "Unfinished worker home copy. Preserve the worker, volume and private files for manual review.")
        codex = codex_target(src)
        deployed = codex_target(releases / current) if prior and action not in ("status", "recover") else None
        expected_policy = browser_profile(src)
        controller = release_module(src, "controller")
        recovering = bool(restoring and prior and worker)
        key = worker_inputs(src)
        require(not bb_upgrade or key == prior["inputs"], "Separate worker build from BB upgrade")
        if box_upgrade:
            require(prior and key != prior["inputs"] and
                    worker_inputs(releases / current, pin_override=src / box_pin.PIN_FILE) == key,
                    "BB Box upgrade permits only the corresponding pinned worker build")
        desired = saved.get("worker") if selected else prior
        require(not selected or desired and desired["inputs"] == key,
                "Target release has no compatible managed worker")
        state = (desired.copy() if desired and desired["inputs"] == key else
                 worker_image(releases, key, prior["machine"] if prior else adoption_machine))
        built = journal.data.get("built", {}).get("worker")
        retry_build = not state["image"] and built and built["tag"] == state["tag"]
        if retry_build:
            require(image_id(state["tag"]) == built["image"], "Interrupted worker build tag drifted")
            state["image"] = built["image"]
        if state["image"] and not selected and not status and state["tag"] in journal.data.get("cleanup", {}) and (
                not prior or prior["tag"] != state["tag"]) and not lifecycle.tagged(docker, state["tag"]):
            require(not journal.active and journal.data["cleanup"][state["tag"]] == state["image"],
                    "Cannot reconcile worker receipt")
            if action == "deploy":
                journal.retire(current, old, docker, files, receipt_only=state["tag"])
                require(state["tag"] not in journal.data["cleanup"], "Worker receipt still referenced")
            state["image"] = None
        if state["image"]:
            require(image_id(state["tag"]) == state["image"], "Worker image tag drifted")
            check_worker_pin(state["image"], pin)
        else:
            print("Build worker image", state["tag"])
        if box_upgrade:
            worker_transition = upgrade_worker()
            print("BB Box upgrade will rebuild the existing enrolled worker" if worker == worker_transition["container"]
                  else "BB Box upgrade worker rebuild already verified", flush=True)
        if fresh:
            print("Bootstrap managed BB settings, plugins and dev-box with persistent home")
    engine_src = None
    if activation and selected:
        # A pending opt-in may target different engine build inputs from current.
        # Only render its checked source. Never run its services in recovery.
        candidate = journal.data["candidate"]
        require(re.fullmatch(SHA, candidate), "Invalid pending candidate")
        engine_src = releases / candidate
        require(not engine_src.is_symlink() and engine_src.is_dir()
                and digest(files(engine_src)) == activation["archive"],
                "Pending activation source changed. Stop for operator review.")
    if network:
        (tmp / "network.json").write_text(json.dumps({
            "networks": {"default": {"name": NETWORK, "external": True}}}))

    def compose(service, *args):
        secondary = service in ("engine", "policy")
        project = "bb-engine" if secondary else "bb"
        cwd = (engine_src or src) / "engine" if secondary else src
        flags = ["-p", project, "--env-file", env.get(project, os.devnull), "-f", "docker-compose.yaml"]
        if network and not secondary:
            flags.extend(["-f", str(tmp / "network.json")])
        if volume and secondary:
            flags.extend(["-f", str(volume)])
        print(project, *args, flush=True)
        return docker("compose", *flags, *args, cwd=cwd, timeout=1800)

    model = {}
    for service in (("bb", "engine") if engine else ("bb",)):
        compose(service, "config", "-q")
        rendered = json.loads(compose(service, "config", "--format", "json"))
        if service == "engine":
            require(rendered["volumes"]["data"]["name"] == "bb-engine_data", "Unexpected engine volume")
        model.update(rendered["services"])
    configured = model["bb"]["environment"].get("BB_BOX_ID")
    require(not configured or configured == box, "BB_BOX_ID must match one existing worker")
    require(model["setup"]["image"] == model["bb"]["image"], "Controller image tag mismatch")
    if box:
        os.environ["BB_BOX_ID"] = box
        model["bb"]["environment"]["BB_BOX_ID"] = box
    firewall = None
    if engine:
        settings = model["engine"]["environment"]
        for cidr in settings["EXTRA_BLOCKED_CIDRS"].split():
            require("/" in cidr and ipaddress.IPv4Network(cidr).prefixlen, "Invalid blocked CIDR")
        firewall = firewall_policy(engine_src or src, settings)
        if managed_engine:
            check_engine_policies(releases / current, src)
            baseline = old.get("firewall")
            if not baseline and "engine" in live:
                baseline = firewall_policy(releases / current, settings)
            require(firewall == baseline, "Engine firewall change requires migration")

    def verify_mounts(items, adoption=False):
        if engine_src:
            check_state({k: v for k, v in items.items() if k in ENGINE}, root, engine_src, model, False)
            items = {k: v for k, v in items.items() if k not in ENGINE}
        check_state(items, root, src, model, adoption)

    verify_mounts(live, not old)

    def controller_sync(apply=True):
        # Copy the worker's gh login file to the running controller, so BB's
        # GitHub plugin shares it. Only after bb runs and its CLI answered.
        github_login.report(github_login.controller_login(worker, apply))

    if not fresh and not offline:
        check_auth()
        check_box_image(previous_pin if on_source else pin)
        check_unmanaged_upgrade()
        check_controller()
    if managed and (not offline or fresh):
        check_codex(codex, worker, box, final=status or adopting, prior=deployed,
                    replacement_image=state["image"])
    wanted = inputs(src, model)
    if activating:
        if activation:
            require(selected or digest(files(src)) == activation["archive"],
                    "Pending activation candidate changed. Stop for operator review.")
            engine_inputs = inputs(engine_src, model) if engine_src else wanted
            # A stopped worker cannot expose its client context until BB Box
            # has checked its enrollment and home and brought it back online.
            defer_client = allow_stopped and not inspect(worker)["State"]["Running"]
            binding = activation_binding(root, network, None if defer_client else worker, firewall, engine_inputs)
            check_activation(activation, binding, live, storage_id, defer_client=defer_client)
        if selected:
            print("Engine activation pending" if activation else "Engine opt-in not yet applied")
            require(not status, "Engine differs from current release")
            for s in ENGINE:
                del wanted[s]
    if selected:
        require(wanted.keys() == saved["images"].keys(), "Engine topology changed. Migrate manually.")
    drift = {s: runtime_mismatch(s, live[s], model[s], src) for s in wanted if s in live}
    if activation and not selected:
        require(not any(drift[s] or limit_mismatch(live[s], model[s]) for s in ENGINE if s in live),
                "Pending engine runtime drift")
    for service, field in drift.items():
        if field:
            print(f"{service} drift: {field}", flush=True)
    # Keep the controller available for thread checks until the last restart.
    changed = [s for s in ("bb-security", "policy", "engine", "bb") if s in wanted and
               (wanted[s] != old.get("inputs", {}).get(s) or s not in live or not live[s]["State"]["Running"] or
                live[s]["Image"] != old["images"][s] or limit_mismatch(live[s], model[s]) or
                drift[s] or
                (s == "bb" and not recovery_matches(src)) or
                (selected and saved["images"][s] != live[s]["Image"]))]
    if activation and not selected:
        changed = [s for s in changed if s not in ENGINE or s not in live or not live[s]["State"]["Running"]]
    if upgrade:
        require(changed == ["bb"] and not drift["bb"] and not limit_mismatch(live["bb"], model["bb"])
                and model["bb"]["image"] == "bb-controller-local:" + candidate_version,
                "BB upgrade requires only controller replacement without service drift")
        if box_upgrade:
            require(inputs(releases / current, model, rendered_at=src)["bb"] == old["inputs"]["bb"]
                    and inputs(releases / current, model, rendered_at=src,
                               pin_override=src / box_pin.PIN_FILE)["bb"] == wanted["bb"],
                    "BB Box upgrade permits only the corresponding pinned controller build")
        if retry:
            tag = model["bb"]["image"]
            image = retry["image"]
            current_image = old["images"]["bb"]
            protected = "bb-deploy/bb:" + current_image.split(":")[1]
            for name, ref, identity in (("bb", tag, image), ("protect-bb", protected, current_image)):
                require(journal.data.get("intent", {}).get(name) == ref
                        and journal.data.get("built", {}).get(name) == dict(tag=ref, image=identity)
                        and lifecycle.tagged(docker, ref) == identity,
                        "Pending BB upgrade image evidence changed. Stop for owner review.")
            require(retry["tag"] == tag and image != current_image and retry["inputs"] == wanted["bb"]
                    and retry["archive"] == digest(files(src)), "Pending BB upgrade inputs changed")
            if worker_transition:
                receipt = dict(tag=state["tag"], image=state["image"])
                require(state["image"] and journal.data.get("built", {}).get("worker") == receipt,
                        "Pending BB Box upgrade worker image evidence changed")
            if not on_source:
                require(target.exists() and recovery_matches(src), "Pending BB release unavailable or changed")
                changed = []
    elif not selected and current and journal.active and not journal.completed and "bb" in changed:
        # A second build could leave a stopped image outside the armed recovery evidence.
        retry = journal.replacement
        tag = model["bb"]["image"]
        require(retry and pins.items() <= retry.items()
                and retry["tag"] == tag and lifecycle.tagged(docker, tag) == retry["image"],
                "Pending BB replacement image evidence changed. Recover current before retrying.")
    if status:
        require(not changed, "Service drift: " + ", ".join(changed))
        verify(worker, engine)
        controller_sync(False)
        if managed:
            print("BB Box", pin["version"], pin["commit"], "worker", state["image"])
            print("Provider inventory:", *(f"{tool}={provider_version(worker, tool)}"
                                           for tool in ("codex", "claude", "pi")))
        print("Health checks passed")
        return
    if offline and not fresh:
        # Only the controller and its required loader may be restored before
        # BB can answer the idle check. Never do worker or engine work first.
        changed.sort(key=("bb-security", "bb", "policy", "engine").index)
    print("Apply:", " ".join(changed) or "no service changes", flush=True)
    if (changed or (managed or controller_changed) and action != "plan") and not fresh and not offline:
        idle()
    if action == "plan":
        controller_sync(False)
        return

    build_pending = bool(managed and not state["image"])
    box_or_controller_change = bool(controller_changed or box_actions)
    publication = bool(not target.exists() or current != sha or adopting or old.get("box") != box)
    needs_mutation = bool(changed or fresh or resume or publication or build_pending
                          or box_or_controller_change or journal.active and not journal.completed)
    if journal.completed:
        if journal.active and not journal.active["start"]["current"] and current:
            lifecycle.remove(setup_record)
            if managed:
                lifecycle.remove(pending)
        journal.finish()
    if not needs_mutation and not journal.data.get("candidate"):
        if managed:
            check_codex(codex, worker, box, final=True)
        controller_sync()
        verify(worker, engine and (not selected or managed_engine))
        journal.retire(current, old, docker, files)
        return
    journal.begin(sha, restoring)
    if not restoring:
        journal.data["stage"] = tmp.name
        journal.save()
    expected = dict(old.get("images", {}))
    if retry:
        expected["bb"] = retry["image"]
    if managed and not state["image"]:
        journal.intent("worker", state["tag"])
        require(not lifecycle.tagged(docker, state["tag"]), "Unverified worker tag. Review before building.")
        command("bash", "worker/build.sh", state["tag"], cwd=src, timeout=3600,
                env=dict(os.environ, TMPDIR=str(tmp)))
        state["image"] = image_id(state["tag"])
        journal.bound("worker", state["tag"], state["image"])
    if managed:
        check_worker_pin(state["image"], pin)
        if box_upgrade and not retry and not build_pending:
            journal.intent("worker", state["tag"])
            journal.bound("worker", state["tag"], state["image"])
    if managed and (build_pending or retry_build):
        releases.mkdir(exist_ok=True)
        lifecycle.write(releases / ("worker-" + key + ".id"), state["image"].encode())
        if adopting:
            check_controller()

    if activation and not selected:
        expected.update(activation["images"])

    def prepare(s):
        if (retry and s == "bb") or (activation and s in ENGINE):
            return
        tag = model[s]["image"]
        if s in expected:
            image = expected[s]
            require(image_id(image) == image, "Current image is unavailable")
            protected = "bb-deploy/" + s + ":" + image.split(":")[1]
            journal.intent("protect-" + s, protected)
            existing = lifecycle.tagged(docker, protected)
            require(not existing or existing == image, "Protected image tag moved")
            if not existing:
                docker("image", "tag", image, protected)
                require(image_id(protected) == image, "Could not protect current image")
                journal.own(protected, image)
            journal.bound("protect-" + s, protected, image)
        journal.intent(s, tag)
        if selected:
            docker("image", "tag", saved["images"][s], tag)
        elif resume and s == "bb":
            docker("image", "tag", live["setup"]["Image"], tag)
        else:
            build = "setup" if s == "bb" else s
            compose(build, "build", build)
        expected[s] = image_id(tag)
        require(not selected or expected[s] == saved["images"][s], "Recovery tag drift")
        journal.bound(s, tag, expected[s])

    deferred = ENGINE if offline and not fresh else ()
    for s in changed:
        if s not in deferred:
            prepare(s)
            if deferred:
                print(f"Prepared {s} images for offline controller recovery", flush=True)

    if changed or (managed and build_pending):
        require(worker_id(allow_stopped=allow_stopped) == (worker, box),
                "Worker changed during build")
        require(not network or bridge() == network, "Network changed during build")
        before_build = {s: (item["Id"], item["State"]["Running"]) for s, item in live.items()}
        now = {s: (item["Id"], item["State"]["Running"])
               for s, item in inventory(engine, allow_stopped=stopped).items()}
        require(before_build == now, "Deployment changed during build")

    if activating and not selected and not activation:
        binding = activation_binding(root, network, worker, firewall, wanted)
    if managed and needs_mutation and (not offline or fresh):
        check_codex(codex, worker, box, prior=deployed,
                    replacement_image=state["image"])

    def check_running_bb():
        image = old["images"]["bb"] if on_source else expected["bb"]
        pin_version = source_version if on_source else candidate_version
        item = inspect("bb")
        require(item["State"]["Running"] and item["Image"] == image
                and (not on_source or item["Id"] == live["bb"]["Id"]),
                "Unexpected running BB image or container")
        require(docker("exec", "bb", "bb", "--version") == pin_version,
                f"Expected running BB {pin_version}. Check the controller image.")
        verify_mounts({"bb": item})
        check_box_image(previous_pin if on_source else pin)

    def guard():
        require(lifecycle.storage(root) == journal.start["storage"], "Controller storage changed")
        if managed_engine:
            require(engine_identity() == storage_id, "Engine volume changed")
            engine_volume(True, live, tmp)
        if upgrade:
            check_running_bb()
            check_unmanaged_upgrade()
        if not fresh and not offline:
            idle()
            check_auth()
            require(worker_id(allow_stopped=allow_stopped) == (worker, box),
                    "Worker changed before apply")
            require(bridge() == network, "Network changed before apply")
            check_controller()
            if worker_transition:
                require(lifecycle.tagged(docker, prior["tag"]) == prior["image"]
                        and lifecycle.tagged(docker, state["tag"]) == state["image"],
                        "BB Box upgrade worker image tags changed before apply")
                require(upgrade_worker() == dict(worker_transition, target=state["image"]),
                        "Original BB Box upgrade worker changed before apply")

    if needs_mutation:
        guard()

    if current and sha != current:
        journal.own(current, old["archive"])
    if bb_upgrade and not retry:
        old_tag = "bb-controller-local:" + source_version
        if live["bb"]["Config"].get("Image") == old_tag and lifecycle.tagged(docker, old_tag) == old["images"]["bb"]:
            journal.own(old_tag, old["images"]["bb"])
    if prior and prior["tag"] != state["tag"]:
        journal.own(prior["tag"], prior["image"])
    if sha != current and not target.exists():
        journal.own(sha, digest(files(src)))

    def observations(before=None):
        # Recovering a failed first adoption still owes the original worker read,
        # even though current does not manage that worker's settings.
        endpoint = (before or {}).get("endpoint") or (codex["endpoint"] if managed else None)
        running = endpoint and worker and inspect(worker)["State"]["Running"]
        result = continuity.observe(docker, worker if running else None, endpoint,
                                    offline=before is None and (offline or fresh), before=before)
        if managed and worker:
            result["endpoint"] = endpoint
            result["install"] = inspect(worker)["Config"]["Labels"]["bbbox.install"]
            if adopting:
                result.update(box=box, machine=state["machine"])
            require(not (before or {}).get("install") or result["install"] == before["install"],
                    "Installation changed during deployment")
        return result

    if not journal.active:
        before = observations()
        if current and "bb" in changed:
            before["replacement"] = dict(pins, image=expected["bb"], tag=model["bb"]["image"])
            if upgrade:
                require(expected["bb"] != old["images"]["bb"], "Upgrade did not produce a new BB image")
                before["replacement"].update(archive=digest(files(src)), inputs=wanted["bb"],
                                             engineVolume=storage_id, controller=live["bb"]["Id"])
                if worker_transition:
                    before["replacement"]["worker"] = dict(worker_transition, target=state["image"])
        journal.arm(before)
    comparison = journal.data["comparison"]
    if comparison.get("install"):
        require(worker and inspect(worker)["Config"]["Labels"]["bbbox.install"] == comparison["install"],
                "Interrupted deployment belongs to another installation. Stop for operator review.")
    if (comparison.get("offline") and current) or (managed and not comparison.get("worker") and prior):
        print("Offline recovery. Earlier observations unavailable for stopped services.", flush=True)
    rendered_at = src
    if not target.exists():
        releases.mkdir(exist_ok=True)
        src.rename(target)
        lifecycle.sync(releases)
    src = target

    def record_addition(container_id):
        service = activation.pop("creating")
        activation["containers"][service] = container_id
        journal.save()

    if activating and not selected:
        if not activation:
            activation = journal.data["activation"] = dict(
                archive=digest(files(src)), binding=binding, images={s: expected[s] for s in ENGINE},
                tags={s: model[s]["image"] for s in ENGINE}, containers={})
            journal.save()
        check_activation(activation, activation_binding(root, network, worker, firewall, wanted),
                         live, engine_identity())
        if not storage_id:
            require(not activation.get("provisioning"), "Interrupted volume creation. Stop for operator review.")
            guard()
            activation["provisioning"] = True
            journal.save()
            docker("volume", "create", "--label", "com.docker.compose.project=bb-engine",
                   "--label", "com.docker.compose.volume=data", "--label",
                   "bb-deploy.attempt=" + journal.data["attempt"], "bb-engine_data")
            storage_id = engine_identity()
            require(storage_id and _volume_metadata("bb-engine_data")["Labels"].get("bb-deploy.attempt")
                    == journal.data["attempt"], "Could not verify new engine volume")
            activation["volume"] = storage_id
            journal.save()
        volume = engine_volume(True, live, tmp)
        # Compose may have started the service before its ID was saved.
        # Bind the validated container before another creation can take its place.
        creating = activation.get("creating")
        if creating in ENGINE and creating in live:
            record_addition(live[creating]["Id"])

    if changed:
        before = {s: (item["Id"], item["State"]["Running"]) for s, item in live.items()}
        now = {s: (item["Id"], item["State"]["Running"])
               for s, item in inventory(engine, allow_stopped=stopped).items()}
        require(worker_id(allow_stopped=allow_stopped)[0] == worker and network == bridge() and before == now,
                "Deployment changed during build")
        if fresh and not resume:
            require(not any((root / "data").iterdir()), "BB home no longer empty")
            if managed and not pending.exists():
                lifecycle.write(pending, b"managed\n")
            require(image_id(model["setup"]["image"]) == expected["bb"], "Setup image drift")
            lifecycle.write(setup_record, dict(revision=sha, image=expected["bb"]))
            compose("setup", "up", "--no-build", "--no-deps", "setup")
            require(inspect("bb-setup")["State"]["ExitCode"] == 0, "Bootstrap failed")
        for s in changed:
            if s in deferred:
                require(not offline, "Controller source check required before engine recovery")
                prepare(s)
            guard()
            require(image_id(model[s]["image"]) == expected[s], "Image changed before startup")
            if s in ENGINE:
                require(engine_identity() == storage_id, "Engine storage changed before apply")
            if activation and s in ENGINE:
                activation["creating"] = s
                journal.save()
                compose(s, "up", "-d", "--wait", "--no-build", "--no-deps", "--no-recreate", s)
                started = inspect(NAMES[s])["Id"]
                require(s not in live or live[s]["Id"] == started, "Pending engine container changed")
                record_addition(started)
            else:
                compose(s, "up", "-d", "--wait", "--no-build", "--no-deps", "--force-recreate", s)
            if s == "bb" and upgrade:
                on_source = False
                check_running_bb()
            if deferred and offline:
                print(f"Recreated {s} for offline controller recovery", flush=True)
            if s == "bb" and worker and (managed or adoption_machine):
                _wait_box_cli()
                selected_worker = managed_box._inspect_worker(worker, box)
                if selected_worker.running:
                    if managed:
                        require(managed_box.check_plugin(pin) == "running", "BB Box source check failed")
                    managed_box._wait_connected(box, selected_worker.name,
                                                state["machine"] if managed else adoption_machine)
            if s == "bb" and offline and not fresh:
                verify(None, False)
                check_box_image(pin)
                idle()
                if managed:
                    check_controller()
                    check_codex(codex, worker, box, prior=deployed,
                                replacement_image=state["image"])
                else:
                    apply_browser()
                offline = False

    if managed:
        verify(None, False)
        check_box_image(pin)
        idle()
        require(worker_id(allow_stopped=allow_stopped) == (worker, box), "Worker changed before apply")
        initial_machine = state["machine"]
        guard()
        if upgrade:
            check_running_bb()
        check_only = adopting or box_upgrade
        controller.converge(src, machine_id=initial_machine, apply=not check_only, status=check_only)
        idle()
        require(seccomp(docker("exec", "bb", "cat", "/etc/bb-box/browser-seccomp.json"))
                == expected_policy, "Controller worker policy differs from release")
        check_codex(codex, worker, box, prior=deployed,
                    replacement_image=state["image"])
        guard()
        created = not worker
        transition = {"upgrade_from": prior["tag"], "before_rebuild": guard} if box_upgrade else {}
        worker, box, state["machine"] = managed_box.converge(
            src, state["tag"], state["image"], worker, box, state["machine"],
            apply=not (adopting or bb_upgrade), status=adopting or bb_upgrade, reserve=reserve,
            expected_seccomp=expected_policy, pin=pin, recovering=recovering, fresh=bootstrap, **transition)
        if created:
            # Bind cold-boot recovery to the assigned ID on the very first release.
            idle()
            os.environ["BB_BOX_ID"] = model["bb"]["environment"]["BB_BOX_ID"] = box
            wanted = inputs(src, model, rendered_at=rendered_at)
            compose("bb", "up", "-d", "--wait", "--no-build", "--no-deps", "--force-recreate", "bb")
            verify(None, False)
            # HTTP health precedes plugin activation on a cold controller.
            _wait_box_cli()
            managed_box.converge(src, state["tag"], state["image"], worker, box, state["machine"],
                                 apply=True, reserve=reserve, expected_seccomp=expected_policy, pin=pin)
        if not initial_machine:
            controller.converge(src, machine_id=state["machine"], apply=True)
        controller.converge(src, machine_id=state["machine"], status=True)
        check_codex(codex, worker, box, final=True)
    controller_sync()
    verify(worker, engine and (not selected or managed_engine))
    if not managed:
        apply_browser()
    require(recovery_matches(src), "Recovery script differs after apply")
    after = inventory(engine, allow_stopped=ENGINE if selected and activating else ())
    verify_mounts(after)
    images = {s: after[s]["Image"] for s in wanted}
    for service in wanted:
        mismatch = (limit_mismatch(after[service], model[service])
                    or runtime_mismatch(service, after[service], model[service], src))
        require(not mismatch, f"{service} {mismatch} differs after apply")
    final_network = bridge()
    require(worker_id()[0] == worker and final_network and (not network or network == final_network),
            "Worker/network changed")
    observations(comparison)
    if comparison.get("machine"):
        managed_box._existing_machine(managed_box._inspect_worker(worker, box), box,
                                      comparison["machine"], apply=False)
    require(images == expected, "Verified service image mismatch")
    check_box_image(pin)
    check_unmanaged_upgrade()
    record = dict(archive=digest(files(src)), inputs=wanted, images=images, network=final_network,
                  box=box, firewall=firewall, bbBoxSource=pin, bbBoxPath=box_pin.SOURCE)
    if managed:
        require(managed_box.check_plugin(pin) == "running", "Could not verify running BB Box before publication")
        state["install"] = inspect(worker)["Config"]["Labels"]["bbbox.install"]
        record["worker"] = state
    require(lifecycle.storage(root) == journal.start["storage"], "Controller storage changed")
    if engine:
        require(engine_identity() == storage_id, "Engine storage changed during apply")
        record["engineVolume"] = storage_id
    if activation:
        binding = activation_binding(root, network, worker, firewall, engine_inputs if selected else wanted)
        check_activation(activation, binding, after, storage_id)
        if selected:
            print("Recovered current. Engine activation pending. Retry the same deployment.")
            return
    if upgrade:
        check_running_bb()
    if not selected and needs_mutation:
        journal.publish(sha, record, tmp)
    if not current:
        lifecycle.remove(setup_record)
        if bootstrap and managed:
            lifecycle.remove(pending)
    journal.finish(recovered=selected or not needs_mutation)
    journal.retire(sha, record, docker, files)
    print("Verified", sha)


def _docker_optional(*args, timeout=60):
    try:
        result = subprocess.run(("docker", *map(str, args)), stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("Docker command failed to complete") from None
    if result.returncode:
        if b"no such volume" in result.stderr.lower():
            return None
        raise RuntimeError(f"{' '.join(map(str, args[:3]))} failed ({result.returncode})")
    return result.stdout.decode().strip()


def _volume_metadata(name):
    if not name:
        return None
    value = _docker_optional("volume", "inspect", name)
    if value is None:
        return None
    try:
        rows = json.loads(value)
    except (ValueError, RecursionError):
        raise RuntimeError("Docker volume inspect returned invalid data") from None
    require(isinstance(rows, list) and len(rows) == 1
            and rows[0].get("Name") == name, "Could not verify the volume")
    return rows[0]


def _home_metadata(name):
    volume = _volume_metadata(name)
    if volume is not None:
        managed_box.check_home_storage(volume)
    return volume


def _worker_home(item, box, *, allow_missing=False):
    labels = item["Config"]["Labels"]
    install = labels.get("bbbox.install")
    require(labels.get("bbbox.box") == box and isinstance(install, str) and bool(install),
            "Could not verify the worker identity")
    name = managed_box.worker_home(item, box)
    require(name, "Worker home is not mounted from its own volume")
    volume = _home_metadata(name)
    if volume is None:
        require(allow_missing, "Worker home volume is missing")
    else:
        expected = {"bbbox.box": box, "bbbox.install": install, "bbbox.home": "true"}
        actual = volume.get("Labels")
        require(isinstance(actual, dict)
                and all(actual.get(key) == value for key, value in expected.items()),
                "Worker home volume labels do not match the worker")
    return name, volume


def _require_stopped(item, label):
    state = item["State"]
    require(state.get("Running") is False and state.get("Paused") is not True
            and state.get("Restarting") is not True and state.get("Pid", 0) == 0
            and state.get("Status") in ("created", "exited"),
            f"Could not stop the {label} safely")


def _wait_box_cli():
    for attempt in range(61):
        try:
            rows = json.loads(docker("exec", "bb", "bb", "box", "machines", "--json"))
            if isinstance(rows, list):
                return
        except (RuntimeError, ValueError, TypeError, RecursionError):
            pass
        if attempt == 60:
            raise RuntimeError("Timed out waiting for the BB Box plugin CLI")
        time.sleep(2)


def main(action, path, sha, *extra):
    require(action in ("plan", "deploy", "recover", "status") and not extra
            and re.fullmatch(SHA, sha), "Invalid action or revision")
    os.umask(0o077)
    root = Path(path)
    require(root.is_absolute() and root != Path("/") and root.resolve(strict=True) == root
            and root.is_dir() and root.stat().st_uid == os.geteuid()
            and not root.stat().st_mode & 0o077, "Expected private deployment directory")
    for child in ("data", "engine", "config", "releases"):
        require(not (root / child).is_symlink(), "Unexpected symlink in deployment root")
    require((root / "data").is_dir(), "Prepare a private data/ directory for UID 1000")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action in ("plan", "status"):
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                deploy(root, action, sha, Path(tmp))
        else:
            current = pointer(root, "current")
            old = _release_metadata(root / "releases", current) if current else {}
            journal = lifecycle.Journal(root, current, old, report=False)
            tmp = journal.stage()
            try:
                deploy(root, action, sha, tmp)
            finally:
                journal.scratch()
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except BlockingIOError:
        sys.exit("Another deployment holds the lock")
    except RuntimeError as err:
        sys.exit(str(err))
    except (OSError, KeyError, ValueError, TypeError, IndexError, tarfile.TarError,
            subprocess.TimeoutExpired) as err:
        sys.exit(f"Deployment failed ({type(err).__name__}). Check host state and command output privately.")
