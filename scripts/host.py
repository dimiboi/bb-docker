"""Remote half of deploy.py. Sent over SSH as python3 -c, no checkout needed."""

import fcntl
import hashlib
import importlib.util
from inspect import signature
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

NAMES = {"bb-security": "bb-security", "setup": "bb-setup", "bb": "bb",
         "policy": "bb-engine-policy", "engine": "bb-engine"}
SHA = r"[0-9a-f]{40}"
NETWORK = "bb_default"
SOCKET = "/var/run/docker.sock"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def command(*args, cwd=None, timeout=60):
    # Never relay inspect data, thread details, build logs or interpolated env.
    result = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL,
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


def inventory(engine, *, restore=False):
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
            require(item["State"]["Running"] or restore and item["State"]["Status"] in ("created", "exited"),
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
                require(mounts["/home/node"]["source"] == str(root / "data"),
                        "Unexpected BB home in release")
    for service, item in live.items():
        mounts = {m["Destination"]: m for m in item["Mounts"]}
        if service in ("setup", "bb"):
            require(mounts["/home/node"]["Source"] == str(root / "data"),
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


def inputs(src, model, *, rendered_at=None):
    # Ignore the release directory itself and files outside the build/bind inputs.
    tree = files(src)
    prefixes = {"bb": ("Dockerfile", ".dockerignore", "controller/package", "entrypoint.sh", "security/recover.sh",
                       "security/seccomp.json", "security/browser-clone.json"), "bb-security": ("security/loader/",),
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
    # SSH sends only this driver. Load helpers from the checked release,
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


def worker_inputs(src):
    paths = ("worker/", "engine/docker", "security/bb-cli/", "security/codex-policy/",
             "security/claude-policy/")
    return digest({p: h for p, h in files(src).items()
                   if p.startswith(paths) and p != "worker/check.sh"})


def image_id(tag):
    value = docker("image", "inspect", "--format", "{{.Id}}", tag)
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", value), "Expected a worker image ID")
    return value


def recovery_options(boxes, worker, box, machine):
    item = inspect(worker)
    if item["State"]["Running"]:
        return {}
    require(machine and any(m["Destination"] == "/home/box" and m["Type"] == "volume"
                            and m["Name"] == f"bbbox-{box}-home" and m["RW"] for m in item["Mounts"]),
            "Recovery requires a recorded machine and its own mounted home")
    # Retained releases before the recovering argument only expose the
    # mounted-home resume path via migrating. They still check volume labels,
    # enrollment, seccomp and the image before starting the machine.
    params = signature(boxes.converge).parameters
    if "migrating" in params and "recovering" not in params:
        return {"migrating": True}
    return {"recovering": True}


def worker_image(releases, key, machine):
    # A build can outlive a failed apply. Keep its exact ID for a migration
    # retry or a later return to these inputs, even if the build cache is gone.
    path = releases / ("worker-" + key + ".id")
    image = None
    if path.exists() or path.is_symlink():
        private(path)
        image = path.read_text()
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "Invalid recorded worker image")
    return dict(inputs=key, tag="bb-deploy/worker:" + key, image=image, machine=machine)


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


def deploy(root, action, sha, tmp):
    releases = root / "releases"
    current, previous = (pointer(root, name) for name in ("current", "previous"))

    def metadata(rev):
        path = releases / (rev + ".json")
        private(path)
        record = json.loads(path.read_text())
        require(record["archive"] == digest(files(releases / rev)), "Stored release has changed")
        return record

    old = metadata(current) if current else {}
    # The current symlink publishes the release and its predecessor together.
    # Older manifests only have the compatibility symlink.
    previous_link = previous
    previous = old.get("previous", previous)
    require(previous is None or re.fullmatch(SHA, previous) and previous != current,
            "Invalid previous revision")
    print(f"current {current or '-'} previous {previous or '-'}", flush=True)
    if previous_link != previous:
        print("Release drift: previous link differs from the recorded predecessor", flush=True)
        require(action != "status", "Run recover to reconcile the previous link")
    env = environment(root)
    engine = "bb-engine" in env
    managed_engine = "engine" in old.get("images", {})
    require(not managed_engine or engine, "Managed engine needs config/engine.env")
    docker("compose", "version")
    restoring = action in ("recover", "rollback") and bool(current)
    setup_record = releases / "setup.json"
    starting = not current and action in ("plan", "deploy") and setup_record.exists()
    live = inventory(engine, restore=restoring or starting)
    volume = engine_volume(managed_engine, live, tmp)
    migration = action == "migrate-worker"
    allow_stopped = migration or (restoring and bool(old.get("worker")))
    worker, box = worker_id(allow_stopped=allow_stopped)
    require(not migration or worker, "Migration requires an existing worker")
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
        for service in sorted(set(old["images"]) | (live.keys() - {"setup"})):
            require(live.get(service, {}).get("Image") == old["images"].get(service),
                    f"{service} image differs from current release")
        require(recovery_matches(releases / current), "Recovery script differs from current release")

    require(status or shutil.disk_usage(root).free >= 2 * 1024**3, "Need 2 GiB free on deployment volume")
    rollback = action in ("rollback", "recover", "status")
    if rollback:
        sha = previous if action == "rollback" else current
        require(sha, "No matching successful release")
    target = releases / sha
    require(not target.is_symlink() and not target.with_suffix(".json").is_symlink(),
            "Unsafe release path")
    src = target if rollback else tmp / "source"
    if rollback:
        saved = metadata(sha)
    else:
        src.mkdir()
        unpack(src)
        # Keep release contents independent of a later engine opt-in at the same SHA.
        if engine or (src / "engine/generate.py").is_file():
            command(sys.executable, "-I", "generate.py", cwd=src / "engine")
        if target.exists():
            require(files(target) == files(src), "Existing release differs from archive")
    prior = old.get("worker")
    # A partial first install may already have started the controller.
    pending = releases / "worker-bootstrap"
    if pending.exists() or pending.is_symlink():
        private(pending)
        require(pending.read_bytes() == b"managed\n", "Unknown worker bootstrap marker")
    bootstrap = not current and (fresh or pending.exists())
    managed, reserve = worker_options(env, src, bootstrap or bool(prior))
    if rollback:
        require(not prior or saved.get("worker"),
                "Cannot cross the worker adoption boundary. Recover the first managed release instead.")
        managed = managed and bool(saved.get("worker"))
    if not managed and (src / "config/box.json").exists():
        print("Worker unmanaged. Explicitly enable BB_MANAGE_WORKER=1 to adopt.")
    if managed and current and not prior:
        print("First managed worker release. Rollback across adoption is unavailable. Keep a full backup.")
    require(not prior or managed, "Refusing to abandon a managed worker")
    require(not migration or managed, "Enable worker management before migration")
    def check_controller():
        plugin = boxes.check_plugin()
        require(not worker or plugin == "running", "Existing worker requires running pinned BB Box")
        controller.converge(src, status=status)
        if not migration:
            boxes.converge(src, state["tag"], state["image"], worker, box,
                           state["machine"], apply=False, reserve=reserve, status=status,
                           expected_seccomp=expected_policy, **resume_worker)

    if managed:
        if not prior and worker and not migration:
            require(not (root / "migrations" / box / "receipt.json").exists(),
                    "Unfinished worker migration. Resume with migrate-worker to verify machine identity.")
        expected_policy = browser_profile(src)
        boxes = release_module(src, "box")
        controller = release_module(src, "controller")
        resume_worker = (recovery_options(boxes, worker, box, prior["machine"])
                         if restoring and prior and worker else {})
        key = worker_inputs(src)
        desired = saved.get("worker") if rollback else prior
        require(not rollback or desired and desired["inputs"] == key,
                "Target release has no compatible managed worker")
        state = (desired.copy() if desired and desired["inputs"] == key else
                 worker_image(releases, key, prior["machine"] if prior else ""))
        if state["image"]:
            require(image_id(state["tag"]) == state["image"], "Worker image tag drifted")
        else:
            print("Build worker image", state["tag"])
        if fresh:
            print("Bootstrap managed BB settings, plugins and dev-box with persistent home")
        elif not offline:
            check_controller()
    if network:
        (tmp / "network.json").write_text(json.dumps({
            "networks": {"default": {"name": NETWORK, "external": True}}}))

    def compose(service, *args):
        secondary = service in ("engine", "policy")
        project = "bb-engine" if secondary else "bb"
        cwd = src / "engine" if secondary else src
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
        firewall = firewall_policy(src, settings)
        if managed_engine:
            check_engine_policies(releases / current, src)
            baseline = old.get("firewall")
            if not baseline and "engine" in live:
                baseline = firewall_policy(releases / current, settings)
            require(firewall == baseline, "Engine firewall change requires migration")
    check_state(live, root, src, model, not old)
    if not fresh and not offline:
        check_auth()
    wanted = inputs(src, model)
    if rollback:
        require(wanted.keys() == saved["images"].keys(), "Engine topology changed. Migrate manually.")
    drift = {s: runtime_mismatch(s, live[s], model[s], src) for s in wanted if s in live}
    for service, field in drift.items():
        if field:
            print(f"{service} drift: {field}", flush=True)
    # Keep the controller available for thread checks until the last restart.
    changed = [s for s in ("bb-security", "policy", "engine", "bb") if s in wanted and
               (wanted[s] != old.get("inputs", {}).get(s) or s not in live or not live[s]["State"]["Running"] or
                live[s]["Image"] != old["images"][s] or limit_mismatch(live[s], model[s]) or
                drift[s] or
                (s == "bb" and not recovery_matches(src)) or
                (rollback and saved["images"][s] != live[s]["Image"]))]
    if status:
        require(not changed, "Service drift: " + ", ".join(changed))
        verify(worker, engine)
        if managed:
            print("BB Box", boxes.PIN[:12], "worker", state["image"])
            print("Provider inventory:", *(f"{tool}={provider_version(worker, tool)}"
                                           for tool in ("codex", "claude", "pi")))
        print("Health checks passed")
        return
    if offline and not fresh:
        # Only the controller and its required loader may be restored before
        # BB can answer the idle check. Never do worker or engine work first.
        changed.sort(key=("bb-security", "bb", "policy", "engine").index)
    print("Apply:", " ".join(changed) or "no service changes", flush=True)
    if (changed or managed and action != "plan") and not fresh and not offline:
        idle()
    if action == "plan":
        return

    rendered_at = src
    if not target.exists():
        releases.mkdir(exist_ok=True)
        src.rename(target)
    src = target
    if managed and not state["image"]:
        command("bash", "worker/build.sh", state["tag"], cwd=src, timeout=3600)
        state["image"] = image_id(state["tag"])
        built = tmp / "worker.id"
        built.write_text(state["image"])
        built.replace(releases / ("worker-" + key + ".id"))
    # Keep images reachable even when Compose rebuilds the same local tag.
    for s, item in live.items():
        if s in changed:
            docker("image", "tag", item["Image"], "bb-deploy/" + s + ":" + item["Image"].split(":")[1])
    for s in changed:
        if rollback:
            docker("image", "tag", saved["images"][s], model[s]["image"])
        else:
            build = "setup" if s == "bb" else s
            compose(build, "build", build)

    if changed:
        before = {s: (item["Id"], item["State"]["Running"]) for s, item in live.items()}
        now = {s: (item["Id"], item["State"]["Running"])
               for s, item in inventory(engine, restore=restoring or starting).items()}
        require(worker_id(allow_stopped=allow_stopped)[0] == worker and network == bridge() and before == now,
                "Deployment changed during build")
        if fresh and not resume:
            require(not any((root / "data").iterdir()), "BB home no longer empty")
            if managed and not pending.exists():
                with pending.open("xb") as marker:
                    marker.write(b"managed\n")
            marker = tmp / "setup.json"
            marker.write_text(json.dumps(dict(revision=sha, image=image_id(model["setup"]["image"]))))
            marker.replace(setup_record)
            compose("setup", "up", "--no-build", "--no-deps", "setup")
            require(inspect("bb-setup")["State"]["ExitCode"] == 0, "Bootstrap failed")
        for s in changed:
            if not fresh and not offline and (s == changed[0] or s in ("bb", "engine")):
                idle()
            compose(s, "up", "-d", "--wait", "--no-build", "--no-deps", "--force-recreate", s)
            if s == "bb" and offline and not fresh:
                verify(None, False)
                idle()
                if managed:
                    check_controller()
                offline = False

    if managed:
        verify(None, False)
        idle()
        require(worker_id(allow_stopped=allow_stopped) == (worker, box), "Worker changed before apply")
        controller.converge(src, apply=True)
        idle()
        require(seccomp(docker("exec", "bb", "cat", "/etc/bb-box/browser-seccomp.json"))
                == expected_policy, "Controller worker policy differs from release")
        if migration:
            migrate = release_module(src, "migrate")
            if any(m["Destination"] == "/home/box" for m in inspect(worker)["Mounts"]):
                machine = migrate.verify_resume(root, worker, box, state["image"])
            else:
                machine = boxes.machine_identity(worker, box)
                require(not state["machine"] or machine == state["machine"], "Migration identity changed")
                migrate.prepare(root, worker, box, state["image"], machine)
            require(not state["machine"] or machine == state["machine"], "Migration identity changed")
            state["machine"] = machine
            idle()
        created = not worker
        worker, box, state["machine"] = boxes.converge(
            src, state["tag"], state["image"], worker, box, state["machine"],
            apply=True, reserve=reserve, expected_seccomp=expected_policy,
            **({"migrating": True} if migration else resume_worker))
        if created:
            # Bind cold-boot recovery to the assigned ID on the very first release.
            idle()
            os.environ["BB_BOX_ID"] = model["bb"]["environment"]["BB_BOX_ID"] = box
            wanted = inputs(src, model, rendered_at=rendered_at)
            compose("bb", "up", "-d", "--wait", "--no-build", "--no-deps", "--force-recreate", "bb")
            verify(None, False)
            boxes.converge(src, state["tag"], state["image"], worker, box, state["machine"],
                           apply=True, reserve=reserve, expected_seccomp=expected_policy)
        controller.converge(src, status=True)
    verify(worker, engine)
    require(recovery_matches(src), "Recovery script differs after apply")
    after = inventory(engine)
    check_state(after, root, src, model, False)
    images = {s: after[s]["Image"] for s in wanted}
    for service in wanted:
        mismatch = (limit_mismatch(after[service], model[service])
                    or runtime_mismatch(service, after[service], model[service], src))
        require(not mismatch, f"{service} {mismatch} differs after apply")
    final_network = bridge()
    require(worker_id()[0] == worker and final_network and (not network or network == final_network),
            "Worker/network changed")
    require(not rollback or images == saved["images"], "Rollback image mismatch")
    record = dict(archive=digest(files(src)), inputs=wanted, images=images, network=final_network,
                  box=box, firewall=firewall, previous=current if current != sha else previous)
    if managed:
        record["worker"] = state
    manifest = tmp / "manifest"
    manifest.write_text(json.dumps(record))
    manifest.replace(releases / (sha + ".json"))
    for name, revision in (("current", sha), ("previous", record["previous"])):
        if not revision and pointer(root, name):
            (root / name).unlink()
        elif revision and pointer(root, name) != revision:
            link = tmp / name
            link.symlink_to("releases/" + revision)
            link.replace(root / name)
    if not current:
        setup_record.unlink(missing_ok=True)
    if bootstrap and managed:
        pending.unlink(missing_ok=True)
    print("Verified", sha)


def main(action, path, sha):
    os.umask(0o077)
    root = Path(path)
    require(action in ("plan", "deploy", "rollback", "recover", "status", "migrate-worker") and re.fullmatch(SHA, sha),
            "Invalid action or revision")
    require(root.is_absolute() and root != Path("/") and root.resolve(strict=True) == root
            and root.is_dir() and root.stat().st_uid == os.geteuid()
            and not root.stat().st_mode & 0o077, "Expected private deployment directory")
    for child in ("data", "engine", "config", "releases"):
        require(not (root / child).is_symlink(), "Unexpected symlink in deployment root")
    require((root / "data").is_dir(), "Prepare a private data/ directory for UID 1000")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            deploy(root, action, sha, Path(tmp))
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
