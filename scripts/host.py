"""Remote half of deploy.py. Runs from a zip application without a host checkout."""

import fcntl
import fnmatch
import gzip
import hashlib
import importlib.util
from importlib.resources import files as package_files
from inspect import signature
import io
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

from scripts.archive import (_archive_path, _manifest, _matches_restore, _read_archive,
                             open_archive_stream)
from scripts.box import verify_existing
from worker import codex_guard

NAMES = {"bb-security": "bb-security", "setup": "bb-setup", "bb": "bb",
         "policy": "bb-engine-policy", "engine": "bb-engine"}
SHA = r"[0-9a-f]{40}"
NETWORK = "bb_default"
SOCKET = "/var/run/docker.sock"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def command(*args, cwd=None, timeout=60, input_bytes=None):
    # Never relay inspect data, thread details, build logs or interpolated env.
    result = subprocess.run(args, cwd=cwd, input=input_bytes,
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


def worker_inputs(src):
    paths = ("worker/", "engine/docker", "security/bb-cli/", "security/codex-policy/",
             "security/claude-policy/")
    return digest({p: h for p, h in files(src).items()
                   if p.startswith(paths) and p != "worker/check.sh"})


def image_id(tag):
    value = docker("image", "inspect", "--format", "{{.Id}}", tag)
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", value), "Expected a worker image ID")
    return value


def recovery_options(boxes, worker, machine):
    item = inspect(worker)
    if item["State"]["Running"]:
        return {}
    require(machine and "recovering" in signature(boxes.converge).parameters,
            "Retained release cannot recover this stopped worker. Preserve its state for manual review.")
    return {"recovering": True}


def boxes_preview(boxes, *args, actions_out=None, **kwargs):
    # Older retained release modules do not accept newer preview outputs.
    if "actions_out" in signature(boxes.converge).parameters:
        kwargs["actions_out"] = actions_out
    return boxes.converge(*args, **kwargs)


def apply_retained_worker(boxes, src, tag, image, worker, box, machine, **options):
    # Retain the selected release's pin and reconciliation, with today's
    # ownership and home checks on each side of its worker operation.
    require(boxes.check_plugin() == "running", "Existing worker requires running pinned BB Box")
    machine = verify_existing(worker, box, machine, wait=True)
    new_worker, new_box, new_machine = boxes.converge(
        src, tag, image, worker, box, machine, apply=True, **options)
    require((new_box, new_machine) == (box, machine), "Managed BB Box worker identity changed")
    verify_existing(new_worker, box, machine, wait=True, require_running=True)
    return new_worker, new_box, new_machine


def converge_controller(controller, src, machine_id, **kwargs):
    # Retained releases own their original concurrency policy on rollback.
    if "machine_id" in signature(controller.converge).parameters:
        kwargs["machine_id"] = machine_id
    return controller.converge(src, **kwargs)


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


def codex_target(src, *, retained=False):
    raw = (src / CODEX_POLICY).read_bytes()
    legacy = retained and not (src / "worker/codex_guard.py").exists()
    names = codex_guard.endpoints(raw, retained=legacy)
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
    if not retained:
        require(names.issuperset(codex_guard.BOOTSTRAP_HOMES),
                "Missing Codex denial for a BB bootstrap home")
    if legacy:
        print("Retained worker predates the enrollment guard. Restoring a deny glob restores the sandbox race.")
    return dict(names=names, endpoint=endpoint, policy=hashlib.sha256(raw).hexdigest(), legacy=legacy)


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
    # The upstream image also seeds an unenrolled loopback package cache.
    # Older retained releases only have an exact rule for the active endpoint.
    extra = homes.keys() - target["names"]
    if target["legacy"] and homes.get("127.0.0.1-38886") is False:
        extra.discard("127.0.0.1-38886")
    require(not extra, "Missing exact Codex denial for an existing BB machine home")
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
        require(target["legacy"] or live["locked"], "BB enrollment directory is writable or missing")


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


def deploy(root, action, sha, tmp):
    releases = root / "releases"
    current, previous = (pointer(root, name) for name in ("current", "previous"))
    old = _release_metadata(releases, current) if current else {}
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
    allow_stopped = restoring and bool(old.get("worker"))
    worker, box = worker_id(allow_stopped=allow_stopped)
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
        saved = _release_metadata(releases, sha)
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
    controller_changed = False
    box_actions = []

    def check_controller():
        nonlocal controller_changed, box_actions
        plugin = boxes.check_plugin()
        require(not worker or plugin == "running", "Existing worker requires running pinned BB Box")
        if rollback and worker:
            verify_existing(worker, box, state["machine"])
        box_actions = []
        _, _, state["machine"] = boxes_preview(
            boxes, src, state["tag"], state["image"], worker, box,
            state["machine"], apply=False, reserve=reserve, status=status,
            expected_seccomp=expected_policy, actions_out=box_actions, **resume_worker)
        controller_changed = converge_controller(controller, src, state["machine"], status=status)

    if managed:
        if not prior and worker:
            receipt = root / "migrations" / box / "receipt.json"
            require(not (receipt.exists() or receipt.is_symlink()),
                    "Unfinished worker home copy. Preserve the worker, volume and private files for manual review.")
        codex = codex_target(src, retained=rollback)
        deployed = codex_target(releases / current, retained=True) if prior and action not in ("status", "recover") else None
        expected_policy = browser_profile(src)
        boxes = release_module(src, "box")
        controller = release_module(src, "controller")
        resume_worker = (recovery_options(boxes, worker, prior["machine"])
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
        if not offline or fresh:
            check_codex(codex, worker, box, final=status, prior=deployed,
                        replacement_image=state["image"])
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

    build_pending = bool(managed and not state["image"])
    box_or_controller_change = bool(managed and (controller_changed or box_actions))
    publication = bool(not target.exists() or current != sha or previous_link != previous)
    needs_mutation = bool(changed or fresh or resume or publication or build_pending
                          or box_or_controller_change)
    # Build every needed image before the backup stops anything. A failed build
    # leaves the running release, backups and pointers untouched.
    if managed and not state["image"]:
        command("bash", "worker/build.sh", state["tag"], cwd=src, timeout=3600)
        state["image"] = image_id(state["tag"])
        releases.mkdir(exist_ok=True)
        built = tmp / "worker.id"
        built.write_text(state["image"])
        built.replace(releases / ("worker-" + key + ".id"))

    def prepare(s):
        # Keep images reachable even when Compose rebuilds the same local tag.
        if s in live:
            image = live[s]["Image"]
            docker("image", "tag", image, "bb-deploy/" + s + ":" + image.split(":")[1])
        if rollback:
            docker("image", "tag", saved["images"][s], model[s]["image"])
        else:
            build = "setup" if s == "bb" else s
            compose(build, "build", build)

    deferred = set()
    if managed and offline and not fresh:
        deferred = {"policy", "engine"}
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
               for s, item in inventory(engine, restore=restoring or starting).items()}
        require(before_build == now, "Deployment changed during build")

    if managed and needs_mutation and (not offline or fresh):
        check_codex(codex, worker, box, prior=deployed,
                    replacement_image=state["image"])
    if action == "deploy" and needs_mutation:
        if not fresh and not offline:
            idle()
            require(worker_id(allow_stopped=allow_stopped) == (worker, box),
                    "Worker changed before pre-deploy backup")
            require(not network or bridge() == network, "Network changed before pre-deploy backup")
        backup_id = _create_backup(
            root, reason="pre-deploy-" + sha[:7], sha=sha, check_healthy=False,
            verify_services=True, automatic=True, include_images=False)
        print(f"Backup {backup_id}", flush=True)
        if not fresh and not offline:
            idle()
            check_auth()
            require(worker_id(allow_stopped=allow_stopped) == (worker, box),
                    "Worker changed during pre-deploy backup")
            require(not network or bridge() == network, "Network changed during pre-deploy backup")

    rendered_at = src
    if not target.exists():
        releases.mkdir(exist_ok=True)
        src.rename(target)
    src = target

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
            if s in deferred:
                require(not offline, "Controller source check required before engine recovery")
                prepare(s)
            if not fresh and not offline and (s == changed[0] or s in ("bb", "engine")):
                idle()
            compose(s, "up", "-d", "--wait", "--no-build", "--no-deps", "--force-recreate", s)
            if deferred and offline:
                print(f"Recreated {s} for offline controller recovery", flush=True)
            if s == "bb" and managed and worker:
                _wait_box_cli()
            if s == "bb" and offline and not fresh:
                verify(None, False)
                idle()
                if managed:
                    check_controller()
                    check_codex(codex, worker, box, prior=deployed,
                                replacement_image=state["image"])
                offline = False

    if managed:
        verify(None, False)
        idle()
        require(worker_id(allow_stopped=allow_stopped) == (worker, box), "Worker changed before apply")
        initial_machine = state["machine"]
        converge_controller(controller, src, initial_machine, apply=True)
        idle()
        require(seccomp(docker("exec", "bb", "cat", "/etc/bb-box/browser-seccomp.json"))
                == expected_policy, "Controller worker policy differs from release")
        check_codex(codex, worker, box, prior=deployed,
                    replacement_image=state["image"])
        created = not worker
        if rollback:
            worker, box, state["machine"] = apply_retained_worker(
                boxes, src, state["tag"], state["image"], worker, box, state["machine"],
                reserve=reserve, expected_seccomp=expected_policy, **resume_worker)
        else:
            worker, box, state["machine"] = boxes.converge(
                src, state["tag"], state["image"], worker, box, state["machine"],
                apply=True, reserve=reserve, expected_seccomp=expected_policy)
        if created:
            # Bind cold-boot recovery to the assigned ID on the very first release.
            idle()
            os.environ["BB_BOX_ID"] = model["bb"]["environment"]["BB_BOX_ID"] = box
            wanted = inputs(src, model, rendered_at=rendered_at)
            compose("bb", "up", "-d", "--wait", "--no-build", "--no-deps", "--force-recreate", "bb")
            verify(None, False)
            # HTTP health precedes plugin activation on a cold controller.
            _wait_box_cli()
            boxes.converge(src, state["tag"], state["image"], worker, box, state["machine"],
                           apply=True, reserve=reserve, expected_seccomp=expected_policy)
        if not initial_machine:
            converge_controller(controller, src, state["machine"], apply=True)
        converge_controller(controller, src, state["machine"], status=True)
        check_codex(codex, worker, box, final=True)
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
        require(boxes.check_plugin() == "running", "Could not verify running BB Box before publication")
        record["worker"] = state
        record["bbBoxSource"] = {"origin": boxes.REPO, "commit": boxes.PIN}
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


# --- Verified backup and full-state restore ---------------------------------

BACKUP_SCHEMA = 1
BACKUP_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[A-Za-z0-9][A-Za-z0-9-]{0,159}")
BACKUP_REASON = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
BACKUP_EXCLUDES = {"backups", "migrations", "maintenance", ".maintenance"}
# Regenerable controller caches/logs excluded from data/ backups.
DATA_BACKUP_EXCLUDES = (".npm", ".bb/logs")
# Regenerable worker-home caches, debug directories and runtime package dirs.
# Keep credentials, machine identity, sessions/thread storage and projects.
WORKER_HOME_EXCLUDES = (
    ".npm/_cacache",
    ".npm/_prebuilds",
    ".npm/_logs",
    "stocktmp",
    ".codex/packages",
    ".cache",
    ".local/share/claude",
    ".local/share/fnm",
    ".bb-machines/*/plugins",
    ".bb-machines/*/npm",
    ".bb-machines/*/plugin-host-artifacts",
    ".bb-machines/*/logs",
)
AUTO_BACKUP_KEEP = 3
CHECKSUM = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9._-]+)")
CONTAINER_ID_FULL = re.compile(r"[0-9a-f]{64}")
METADATA = {"manifest.json", "SHA256SUMS", "RESTORE.md"}
VOLUME_HELPERS = {"worker-home.tar.gz", "engine-data.tar.gz"}
EXCLUDE_PATTERN = re.compile(r"[A-Za-z0-9._*/-]+")


def _backup_private(path, *, directory):
    info = path.lstat()
    matches = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    require(matches and info.st_uid == os.geteuid() and not info.st_mode & 0o077
            and (directory or info.st_nlink == 1),
            "Expected private backup files and directories")


def _fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _backup_reason(reason):
    if not isinstance(reason, str):
        return "manual"
    text = re.sub(r"[^a-z0-9]+", "-", reason.lower()).strip("-")[:48].strip("-")
    return text or "manual"


def _backups_directory(root, *, create=False):
    path = root / "backups"
    require(not path.is_symlink(), "Unexpected symlink in backup storage")
    if create and not path.exists():
        os.mkdir(path, 0o700)
        os.chmod(path, 0o700)
        _fsync_directory(root)
    if path.exists():
        _backup_private(path, directory=True)
    return path


def _unique_backup_id(backups, base):
    candidate, number = base, 1
    while (backups / candidate).exists() or (backups / candidate).is_symlink():
        number += 1
        candidate = f"{base}-{number}"
    require(bool(BACKUP_ID.fullmatch(candidate)), "Invalid backup ID")
    return candidate


def _fsync_backup_files(directory):
    for path in sorted(directory.rglob("*")):
        if path.is_file() and not path.is_symlink():
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    _fsync_directory(directory)


def _sha256_file(path):
    digest_value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest_value.update(block)
    return digest_value.hexdigest()


def _is_excluded(path, excludes):
    parts = path.split("/")
    for index in range(1, len(parts) + 1):
        prefix = "/".join(parts[:index])
        if any(fnmatch.fnmatchcase(prefix, pattern) for pattern in excludes):
            return True
    return False


def _tree_size(path, excludes=()):
    total = 0
    if path.is_symlink() or not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    for current, directories, filenames in os.walk(path, followlinks=False):
        root = Path(current)
        kept = []
        for name in directories:
            relative = (root / name).relative_to(path).as_posix()
            if name not in BACKUP_EXCLUDES and not _is_excluded(relative, excludes):
                kept.append(name)
        directories[:] = kept
        for name in filenames:
            if name in BACKUP_EXCLUDES:
                continue
            item = root / name
            relative = item.relative_to(path).as_posix()
            if _is_excluded(relative, excludes):
                continue
            try:
                info = item.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def _tar_xattrs(path):
    headers = {}
    try:
        names = os.listxattr(path, follow_symlinks=False)
    except (AttributeError, OSError):
        return headers
    for name in names:
        try:
            value = os.getxattr(path, name, follow_symlinks=False)
        except OSError:
            continue
        headers["SCHILY.xattr." + name] = value.decode("utf-8", "surrogateescape")
    return headers


def _tar_add(tar, path, arcname, inodes, excludes=()):
    info = path.lstat()
    member = tarfile.TarInfo(arcname)
    member.uid, member.gid = info.st_uid, info.st_gid
    member.mode = info.st_mode & 0o7777
    member.mtime = int(info.st_mtime)
    member.pax_headers = _tar_xattrs(path)
    if stat.S_ISDIR(info.st_mode):
        member.type = tarfile.DIRTYPE
        tar.addfile(member)
        for child in sorted(path.iterdir(), key=lambda item: item.name):
            child_name = arcname + "/" + child.name
            if child.name in BACKUP_EXCLUDES or _is_excluded(child_name, excludes):
                continue
            _tar_add(tar, child, child_name, inodes, excludes)
    elif stat.S_ISLNK(info.st_mode):
        member.type = tarfile.SYMTYPE
        member.linkname = os.readlink(path)
        tar.addfile(member)
    elif stat.S_ISREG(info.st_mode):
        key = (info.st_dev, info.st_ino)
        if info.st_nlink > 1 and key in inodes:
            member.type = tarfile.LNKTYPE
            member.linkname = inodes[key]
            tar.addfile(member)
        else:
            inodes[key] = arcname
            member.type = tarfile.REGTYPE
            member.size = info.st_size
            with path.open("rb") as stream:
                tar.addfile(member, stream)
    elif stat.S_ISFIFO(info.st_mode):
        member.type = tarfile.FIFOTYPE
        tar.addfile(member)
    else:
        raise RuntimeError("Backup contains an unsupported file type")


def _gnu_tar():
    try:
        result = subprocess.run(["tar", "--version"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and b"GNU tar" in result.stdout


def _host_tar_create(root, archive, members, excludes=()):
    members = [name for name in members if (root / name).exists() or (root / name).is_symlink()]
    require(members, "No backup files are present for a component")
    compressed = archive.name.endswith(".gz")
    if _gnu_tar():
        arguments = ["tar", "-C", str(root), "--format=pax", "--numeric-owner",
                     "--xattrs", "--xattrs-include=*", "--acls"]
        for name in sorted(BACKUP_EXCLUDES):
            arguments.extend(("--exclude=" + name, "--exclude=*/" + name))
        for pattern in excludes:
            arguments.append("--exclude=" + pattern)
        arguments.extend(("-czf" if compressed else "-cf", str(archive), *members))
        result = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=3600)
        require(result.returncode == 0, "Could not create a backup archive")
        archive.chmod(0o600)
        return
    mode = "w:gz" if compressed else "w"
    options = {"format": tarfile.PAX_FORMAT}
    if compressed:
        options["compresslevel"] = 6
    with tarfile.open(archive, mode, **options) as tar:
        inodes = {}
        added = set()
        for name in members:
            parts = PurePosixPath(name).parts
            for depth in range(1, len(parts)):
                parent = "/".join(parts[:depth])
                if parent in added:
                    continue
                parent_path = root / parent
                if parent_path.is_dir() and not parent_path.is_symlink():
                    info = parent_path.lstat()
                    member = tarfile.TarInfo(parent)
                    member.type = tarfile.DIRTYPE
                    member.uid, member.gid = info.st_uid, info.st_gid
                    member.mode = info.st_mode & 0o7777
                    member.mtime = int(info.st_mtime)
                    member.pax_headers = _tar_xattrs(parent_path)
                    tar.addfile(member)
                    added.add(parent)
            _tar_add(tar, root / name, name, inodes, excludes)
            added.add(name)
    archive.chmod(0o600)


def _apply_xattrs(path, headers, *, symlink=False):
    for key, value in headers.items():
        if not key.startswith("SCHILY.xattr."):
            continue
        name = key[len("SCHILY.xattr."):]
        data = value.encode("utf-8", "surrogateescape")
        try:
            if symlink:
                try:
                    os.setxattr(path, name, data, follow_symlinks=False)
                except TypeError:
                    continue
            else:
                os.setxattr(path, name, data)
        except OSError as error:
            if error.errno not in (95, 45, 1):
                raise


def _apply_owner(path, member, *, symlink=False):
    try:
        current = os.lstat(path)
    except OSError:
        current = None
    if current is not None and (current.st_uid, current.st_gid) == (member.uid, member.gid):
        return
    try:
        if symlink:
            try:
                os.chown(path, member.uid, member.gid, follow_symlinks=False)
            except TypeError:
                pass
        else:
            os.chown(path, member.uid, member.gid)
    except PermissionError:
        if os.geteuid() != 0:
            raise RuntimeError("Could not restore archive ownership") from None
        raise


def _python_extract(archive, destination):
    with tarfile.open(archive, "r:*") as tar:
        members = list(tar)
        members.sort(key=lambda member: (len(_archive_path(member.name).split("/")),
                                         not member.isdir(), member.name))
        directories = []
        links = []
        for member in members:
            name = _archive_path(member.name)
            target = destination if name == "." else destination / name
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                directories.append((target, member))
            elif member.isreg():
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                with tar.extractfile(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                _apply_owner(target, member)
                os.chmod(target, member.mode & 0o7777)
                _apply_xattrs(target, member.pax_headers)
                os.utime(target, (member.mtime, member.mtime))
            elif member.issym():
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.symlink(member.linkname, target)
                try:
                    os.chown(target, member.uid, member.gid, follow_symlinks=False)
                except (PermissionError, TypeError):
                    if os.geteuid() == 0:
                        raise
                _apply_xattrs(target, member.pax_headers, symlink=True)
                try:
                    os.utime(target, (member.mtime, member.mtime), follow_symlinks=False)
                except (NotImplementedError, OSError):
                    pass
            elif member.islnk():
                links.append((target, member))
            elif member.isfifo():
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.mkfifo(target, member.mode & 0o7777)
                _apply_owner(target, member)
                os.chmod(target, member.mode & 0o7777)
        for target, member in links:
            source = destination / _archive_path(member.linkname)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() or target.is_symlink():
                target.unlink()
            os.link(source, target)
        for target, member in reversed(directories):
            _apply_owner(target, member)
            _apply_xattrs(target, member.pax_headers)
            os.chmod(target, member.mode & 0o7777)
            os.utime(target, (member.mtime, member.mtime))


def _verify_tree_archive(path, *, require_root=True):
    try:
        with path.open("rb") as stream:
            entries, anchors = _read_archive(stream, require_root=require_root)
    except (OSError, tarfile.TarError, EOFError):
        raise RuntimeError("Backup archive could not be read") from None
    return entries, anchors


def _extract_host_archive(archive, destination):
    _verify_tree_archive(archive, require_root=False)
    if _gnu_tar():
        arguments = ["tar", "-C", str(destination),
                     "-xzpf" if archive.name.endswith(".gz") else "-xpf", str(archive),
                     "--numeric-owner", "--same-owner", "--delay-directory-restore",
                     "--xattrs", "--xattrs-include=*", "--acls"]
        result = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=3600)
        require(result.returncode == 0, "Could not extract a backup archive")
    else:
        try:
            _python_extract(archive, destination)
        except (OSError, tarfile.TarError, EOFError):
            raise RuntimeError("Could not extract a backup archive") from None


def _verify_image_tar(path, records):
    names, manifest_bytes = set(), None
    try:
        with path.open("rb") as raw:
            stream = open_archive_stream(raw)
            try:
                with tarfile.open(fileobj=stream, mode="r:") as archive:
                    for member in archive:
                        name = _archive_path(member.name)
                        require(name not in names, "Image archive has a duplicate path")
                        require(member.type in (tarfile.DIRTYPE, tarfile.REGTYPE, tarfile.AREGTYPE,
                                                tarfile.SYMTYPE, tarfile.LNKTYPE),
                                "Image archive has an unsupported file type")
                        names.add(name)
                        if name == "manifest.json" and member.isfile():
                            manifest_bytes = archive.extractfile(member).read()
                    stream.seek(archive.offset)
                    require(stream.read(1024) == bytes(1024)
                            and all(block.count(0) == len(block)
                                    for block in iter(lambda: stream.read(1024 * 1024), b"")),
                            "Image archive is incomplete")
            finally:
                if stream is not raw:
                    stream.close()
    except RuntimeError:
        raise
    except (OSError, tarfile.EOFError, tarfile.TarError):
        raise RuntimeError("Image archive could not be read") from None
    if not records:
        return
    require(manifest_bytes is not None, "Image archive is missing manifest.json")
    try:
        manifest = json.loads(manifest_bytes)
    except (ValueError, RecursionError):
        raise RuntimeError("Image archive manifest is invalid") from None
    require(isinstance(manifest, list) and all(isinstance(row, dict) for row in manifest),
            "Image archive manifest is invalid")
    configs, tags = set(), set()
    for row in manifest:
        config = row.get("Config")
        if isinstance(config, str):
            name = config.split("/")[-1]
            configs.add(name[:-5] if name.endswith(".json") else name)
        for tag in row.get("RepoTags") or []:
            if isinstance(tag, str) and "<none>" not in tag:
                tags.add(tag)
    for record in records:
        hex_id = record["id"].split(":", 1)[1]
        require(hex_id in configs, "Image archive is missing a recorded image ID")
        for tag in record.get("tags", []):
            require(tag in tags, "Image archive is missing a recorded image tag")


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


def _load_box_id(root):
    path = root / "config" / "bb.env"
    if not path.is_file() or path.is_symlink():
        return
    try:
        text = path.read_text()
    except (OSError, UnicodeError):
        return
    selected = re.findall(r"^\s*BB_BOX_ID\s*=(.*)$", text, re.M)
    if len(selected) != 1:
        return
    value = selected[0].strip().strip("'\"")
    if value and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", value):
        os.environ["BB_BOX_ID"] = value


def _backup_inventory(root):
    names = set(docker("ps", "-a", "--format", "{{.Names}}").splitlines())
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
        live[service] = item
    return live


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
            and rows[0].get("Name") == name, "Could not verify the backup volume")
    return rows[0]


def _home_labels(worker, box):
    return {"bbbox.box": box, "bbbox.install": worker["Config"]["Labels"].get("bbbox.install"),
            "bbbox.home": "true"}


def _worker_record(root, worker, box, live, *, strict):
    if not worker:
        return {"present": False}
    item = inspect(worker)
    labels = item["Config"]["Labels"]
    install = labels.get("bbbox.install")
    require(isinstance(install, str) and install and labels.get("bbbox.box") == box
            and isinstance(labels.get("bbbox.name"), str) and bool(labels.get("bbbox.name")),
            "Could not verify the worker identity")
    homes = [mount for mount in item.get("Mounts", [])
             if mount.get("Destination") == "/home/box"]
    require(len(homes) == 1 and homes[0].get("Type") == "volume"
            and homes[0].get("Name") == f"bbbox-{box}-home" and homes[0].get("RW") is True,
            "Worker home is not mounted from its own volume")
    volume_name = homes[0]["Name"]
    volume = _volume_metadata(volume_name)
    volume_present = volume is not None
    if volume is None:
        require(not strict, "Worker home volume is missing")
    else:
        expected_labels = _home_labels(item, box)
        require(all((volume.get("Labels") or {}).get(key) == value
                    for key, value in expected_labels.items()),
                "Worker home volume labels do not match the worker")
    machine = ""
    bb_running = "bb" in live and live["bb"]["State"]["Running"]
    if bb_running:
        try:
            rows = json.loads(docker("exec", "bb", "bb", "box", "machines", "--json"))
            match = [row for row in rows if row.get("id") == box]
            require(len(match) == 1 and match[0].get("name") == labels.get("bbbox.name"),
                    "Could not match the worker to its BB Box record")
            enrol = match[0].get("enrol") or {}
            require(enrol.get("state") != "failed", "Worker enrollment failed")
            host_id = enrol.get("hostId")
            if isinstance(host_id, str):
                machine = host_id
        except (RuntimeError, ValueError, TypeError, KeyError, RecursionError):
            if strict:
                raise
    return {
        "present": True,
        "box": box,
        "container": worker,
        "image": item["Image"],
        "install": install,
        "name": labels.get("bbbox.name"),
        "machine": machine,
        "volume": volume_name,
        "volumePresent": volume_present,
        "volumeLabels": (volume.get("Labels") or {}) if volume is not None else {},
    }


def _engine_record(live):
    item = live.get("engine")
    present = item is not None
    volume = _volume_metadata("bb-engine_data")
    return {
        "present": present,
        "image": item["Image"] if present else None,
        "volume": "bb-engine_data" if volume is not None else None,
        "volumeLabels": (volume.get("Labels") or {}) if volume is not None else {},
    }


def _pointer_safe(root, name):
    try:
        return pointer(root, name)
    except (SystemExit, RuntimeError, OSError):
        return None


def _observe_bb_box_source(root, current, *, bb_running):
    if not current or not bb_running:
        return "unknown"
    try:
        pin = _release_metadata(root / "releases", current).get("bbBoxSource")
        if not isinstance(pin, dict):
            return "unknown"
        origin, commit = pin.get("origin"), pin.get("commit")
        if (not isinstance(origin, str) or not re.fullmatch(
                r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git", origin)
                or not isinstance(commit, str) or not re.fullmatch(SHA, commit)):
            return "unknown"
        source = json.loads(docker("exec", "bb", "bb", "plugin", "source", "bb-box", "--json"))
        requested, resolved = source.get("requested"), source.get("resolved")
        if not all(isinstance(value, str) and value.strip() for value in (requested, resolved)):
            return "unknown"
        if requested == f"git:{origin}@{commit}" and resolved == f"{origin}@{commit} ({commit[:12]})":
            return "match"
        return "mismatch"
    except (SystemExit, OSError, RuntimeError, ValueError, AttributeError, KeyError, TypeError,
            RecursionError, subprocess.SubprocessError):
        return "unknown"


def _restore_source_matches(manifest):
    current = manifest["releases"].get("current")
    if not current or not manifest["worker"]["present"]:
        return True
    return manifest.get("bbBoxCompatibility") == {"release": current, "status": "match"}


def _collect_images(root, live, worker):
    records = {}

    def add(image, source, tags=()):
        require(isinstance(image, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", image),
                "Unexpected image ID in backup inventory")
        record = records.setdefault(image, {"id": image, "tags": set(), "sources": set()})
        record["sources"].add(source)
        for tag in tags:
            if isinstance(tag, str) and tag and "<none>" not in tag:
                record["tags"].add(tag)

    for service in ("bb", "bb-security", "policy", "engine"):
        if service in live:
            add(live[service]["Image"], "container:" + service)
    if worker:
        add(inspect(worker)["Image"], "worker")
    releases = {}
    for name in ("current", "previous"):
        revision = _pointer_safe(root, name)
        releases[name] = revision
        if revision:
            path = root / "releases" / (revision + ".json")
            try:
                if not path.is_symlink():
                    record = json.loads(path.read_text())
                    if isinstance(record, dict):
                        for service, image in (record.get("images") or {}).items():
                            if isinstance(service, str):
                                add(image, "release:" + revision + ":" + service)
                        worker_record = record.get("worker")
                        if isinstance(worker_record, dict) and worker_record.get("image"):
                            add(worker_record["image"], "release:" + revision + ":worker")
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                pass
    result = []
    for image_id_value, record in sorted(records.items()):
        try:
            raw = docker("image", "inspect", image_id_value)
            rows = json.loads(raw)
            require(isinstance(rows, list) and len(rows) == 1
                    and rows[0].get("Id") == image_id_value,
                    "Could not inspect backup image")
        except (RuntimeError, ValueError, TypeError, RecursionError):
            raise RuntimeError("Could not inspect backup image") from None
        tags = [tag for tag in rows[0].get("RepoTags") or []
                if isinstance(tag, str) and tag and "<none>" not in tag]
        record["tags"].update(tags)
        size = rows[0].get("Size")
        result.append({
            "id": image_id_value,
            "tags": sorted(record["tags"]),
            "sources": sorted(record["sources"]),
            "size": size if type(size) is int and size > 0 else 0,
        })
    return result


def _volume_helper(volume, image, *, read_only, script, stdin_file=None, stdout_file=None,
                   capture=False):
    mount = f"type=volume,source={volume},target=/migration,volume-nocopy"
    if read_only:
        mount += ",readonly"
    arguments = [
        "run", "--rm", "--interactive", "--pull", "never", "--network", "none",
        "--log-driver", "none", "--read-only", "--security-opt", "no-new-privileges",
        "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE",
        "--cap-add", "CHOWN", "--cap-add", "FOWNER", "--cap-add", "FSETID",
        "--cap-add", "SETFCAP", "--workdir", "/migration", "--mount", mount,
        "--env", "PATH=/usr/sbin:/usr/bin:/sbin:/bin", "--env", "TAR_OPTIONS=",
        "--entrypoint", "/bin/sh", image, "-c", script,
    ]
    input_stream = stdin_file if stdin_file is not None else subprocess.DEVNULL
    if stdout_file is not None:
        output_stream = stdout_file
    elif capture:
        output_stream = subprocess.PIPE
    else:
        output_stream = subprocess.DEVNULL
    try:
        result = subprocess.run(["docker", *arguments], stdin=input_stream,
                                stdout=output_stream, stderr=subprocess.PIPE, timeout=3600)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("Backup volume helper failed to complete") from None
    require(result.returncode == 0, "Backup volume helper failed")
    return result.stdout or b""


def _validate_excludes(patterns):
    require(all(isinstance(pattern, str) and EXCLUDE_PATTERN.fullmatch(pattern)
                and not pattern.startswith("/") and ".." not in pattern.split("/")
                for pattern in patterns), "Invalid backup exclusion pattern")


def _tar_exclude_flags(patterns, prefix="./"):
    return " ".join("--exclude=" + shlex.quote(prefix + pattern) for pattern in patterns)


def _volume_measure(volume, image, excludes=()):
    require(isinstance(image, str) and image, "No image is available to measure the volume")
    flags = _tar_exclude_flags(excludes)
    script = "exec du -sb " + (flags + " " if flags else "") + "."
    output = _volume_helper(volume, image, read_only=True, script=script, capture=True)
    fields = output.split()
    require(fields and fields[0].isdigit(), "Could not measure backup volume size")
    return int(fields[0])


def _volume_capture(volume, image, path, staging, excludes=()):
    flags = _tar_exclude_flags(excludes)
    script = ("exec tar -cf - --format=pax --numeric-owner "
              "--xattrs --xattrs-include='*' --acls "
              + (flags + " " if flags else "") + ".")
    with path.open("wb") as output:
        _volume_helper(volume, image, read_only=True, script=script, stdout_file=output)
    path.chmod(0o600)
    expected = _archive_manifest(path, require_root=True)
    with tempfile.TemporaryFile(dir=staging) as readback:
        _volume_helper(volume, image, read_only=True, script=script, stdout_file=readback)
        readback.seek(0)
        entries, anchors = _read_archive(readback, require_root=True)
        actual = _manifest(entries, anchors)
    require(_matches_restore(expected, actual), "Volume readback does not match its archive")
    return expected


def _engine_volume_has_workloads(volume, image):
    require(isinstance(image, str) and image, "No image is available to inspect the engine volume")
    script = (
        "set -eu\n"
        "found=0\n"
        "for f in containers/*/config.v2.json; do [ -f \"$f\" ] && found=1; done\n"
        "for d in volumes/*/_data; do [ -d \"$d\" ] && found=1; done\n"
        "if [ \"$found\" = 1 ]; then echo yes; else echo no; fi\n"
    )
    output = _volume_helper(volume, image, read_only=True, script=script, capture=True)
    require(output.strip() in (b"yes", b"no"), "Could not inspect backup engine volume")
    return output.strip() == b"yes"


def _preserve_excluded_volume_paths(volume, image, excludes, path):
    _validate_excludes(excludes)
    if not excludes:
        return None
    script = (
        "set -eu\n"
        "paths=''\n"
        "for pattern in " + " ".join(excludes) + "; do\n"
        "  for match in $pattern; do\n"
        "    if [ -e \"$match\" ] || [ -L \"$match\" ]; then\n"
        "      paths=\"$paths $match\"\n"
        "    fi\n"
        "  done\n"
        "done\n"
        "[ -n \"$paths\" ] || exit 0\n"
        "exec tar -cf - --format=pax --numeric-owner --xattrs "
        "--xattrs-include='*' --acls $paths\n"
    )
    with path.open("wb") as output:
        _volume_helper(volume, image, read_only=True, script=script, stdout_file=output)
    path.chmod(0o600)
    return path if path.stat().st_size else None


def _archive_manifest(path, *, require_root=True):
    with path.open("rb") as stream:
        entries, anchors = _read_archive(stream, require_root=require_root)
    return _manifest(entries, anchors)


def _backup_estimate(root, images, worker, engine, helper_image, *, include_images):
    total = _tree_size(root / "data", DATA_BACKUP_EXCLUDES)
    total += sum(_tree_size(root / name) for name in ("config", "engine", "releases"))
    if include_images:
        total += sum(record.get("size", 0) for record in images)
    if worker.get("present") and worker.get("volumePresent", True) and worker.get("volume"):
        total += _volume_measure(worker["volume"], helper_image, WORKER_HOME_EXCLUDES)
    if engine.get("volumeIncluded", True) and engine.get("volume"):
        total += _volume_measure(engine["volume"], helper_image)
    return total


def _compress_file(source, destination):
    # Compression happens after services restart; favor downtime over archive size.
    with source.open("rb") as reader, gzip.open(destination, "wb", compresslevel=1) as writer:
        shutil.copyfileobj(reader, writer, 1024 * 1024)
    destination.chmod(0o600)
    source.unlink()


def _require_stopped(item, label):
    state = item["State"]
    require(state.get("Running") is False and state.get("Paused") is not True
            and state.get("Restarting") is not True and state.get("Pid", 0) == 0
            and state.get("Status") in ("created", "exited"),
            f"Could not stop the {label} safely")


def _wait_controller_health():
    for attempt in range(61):
        try:
            docker("exec", "bb", "curl", "-fsS", "--max-time", "5",
                   "http://127.0.0.1:38886/health")
            return
        except RuntimeError:
            if attempt == 60:
                raise
            time.sleep(2)


def _wait_worker_connected(box, name, machine_id):
    for attempt in range(61):
        try:
            boxes = json.loads(docker("exec", "bb", "bb", "box", "machines", "--json"))
            match = [row for row in boxes if row.get("id") == box]
            if len(match) == 1 and match[0].get("name") == name and match[0].get("state") == "ready":
                enrol = match[0].get("enrol") or {}
                host_id = enrol.get("hostId")
                require(not (machine_id and host_id and host_id != machine_id),
                        "BB Box machine ID changed during backup or restore")
                if enrol.get("state") == "enrolled" and isinstance(host_id, str) and host_id:
                    machines = json.loads(docker("exec", "bb", "bb", "machine", "list", "--json"))
                    found = [row for row in machines if row.get("id") == host_id]
                    if len(found) == 1 and found[0].get("status") == "connected":
                        require(not machine_id or host_id == machine_id,
                                "BB machine identity changed during backup or restore")
                        return host_id
        except RuntimeError as error:
            if "machine ID changed" in str(error):
                raise
        except (ValueError, TypeError, KeyError, RecursionError):
            pass
        if attempt == 60:
            raise RuntimeError("Timed out waiting for the BB Box machine to connect")
        time.sleep(2)
    raise RuntimeError("Timed out waiting for the BB Box machine to connect")


def _container_running(name):
    try:
        return bool(inspect(name)["State"].get("Running"))
    except RuntimeError:
        return False


def _container_exists(name):
    return name in docker("ps", "-a", "--format", "{{.Names}}").splitlines()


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


def _start_worker_via_box(worker_record, worker_id_value):
    box = worker_record["box"]
    last_error = None
    for attempt in range(61):
        try:
            rows = json.loads(docker("exec", "bb", "bb", "box", "machines", "--json"))
            if not isinstance(rows, list):
                raise RuntimeError("Unexpected BB Box machine list")
            docker("exec", "bb", "bb", "box", "start", box,
                   "--machine", timeout=600)
            return
        except (RuntimeError, ValueError, TypeError, RecursionError) as error:
            last_error = error
            if _container_running(worker_id_value):
                return
            if attempt == 60:
                raise RuntimeError(
                    "Could not start the BB Box worker: " + str(last_error)) from None
            time.sleep(2)


def _start_runtime(worker_record, engine_record, *, start_controller, start_worker,
                   start_engine, verify_services, ensure_loaders=False, strict=True,
                   machine_expected=""):
    if ensure_loaders:
        for loader in ("bb-security", "bb-engine-policy"):
            if _container_exists(loader) and not _container_running(loader):
                docker("start", loader, timeout=120)
    if start_controller and _container_exists("bb"):
        if not _container_running("bb"):
            docker("start", "bb", timeout=120)
        if verify_services or strict or start_worker or machine_expected:
            if verify_services or strict:
                _wait_controller_health()
            else:
                try:
                    for _ in range(31):
                        try:
                            docker("exec", "bb", "curl", "-fsS", "--max-time", "5",
                                   "http://127.0.0.1:38886/health")
                            break
                        except RuntimeError:
                            time.sleep(2)
                except RuntimeError:
                    pass
    if start_worker and worker_record.get("present"):
        worker_id_value = worker_record.get("container") or worker_id(allow_stopped=True)[0]
        if _container_running(worker_id_value):
            pass
        elif _container_exists("bb") and _container_running("bb"):
            try:
                _start_worker_via_box(worker_record, worker_id_value)
            except RuntimeError:
                if strict:
                    raise
                if not _container_running(worker_id_value):
                    docker("start", worker_id_value, timeout=120)
            if verify_services or strict or machine_expected:
                seen = _wait_worker_connected(worker_record["box"], worker_record.get("name", ""),
                                              machine_expected or worker_record.get("machine", ""))
                if machine_expected:
                    require(seen == machine_expected, "BB machine identity changed during restore")
        else:
            if not _container_running(worker_id_value):
                docker("start", worker_id_value, timeout=120)
    if start_engine and engine_record.get("present"):
        if not _container_running("bb-engine"):
            docker("start", "bb-engine", timeout=120)
        if verify_services:
            for attempt in range(61):
                try:
                    if inspect("bb-engine")["State"]["Health"]["Status"] == "healthy":
                        break
                except (RuntimeError, KeyError, TypeError):
                    pass
                if attempt == 60:
                    raise RuntimeError("Timed out waiting for the engine to become healthy")
                time.sleep(2)
    if verify_services:
        worker_up = bool(worker_record.get("present")) and _container_running(
            worker_record.get("container", ""))
        engine_up = bool(engine_record.get("present")) and _container_running("bb-engine")
        if _container_exists("bb"):
            verify(worker_record.get("container") if worker_up else None,
                   engine_up and worker_up)
        if worker_up and worker_record.get("machine"):
            seen = _wait_worker_connected(worker_record["box"], worker_record.get("name", ""),
                                          worker_record["machine"])
            require(seen == worker_record["machine"], "BB machine identity changed")


def _write_private(path, data):
    with path.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(0o600)


def _checksum_text(directory, names):
    lines = []
    for name in sorted(set(names)):
        lines.append(f"{_sha256_file(directory / name)}  {name}")
    return ("\n".join(lines) + "\n").encode()


def _validate_backup(directory, backup_id):
    require(bool(BACKUP_ID.fullmatch(backup_id)), "Invalid backup ID")
    require(directory.is_dir() and not directory.is_symlink(), "Backup directory is missing")
    _backup_private(directory, directory=True)
    for name in METADATA:
        path = directory / name
        require(not path.is_symlink() and path.is_file(), f"Backup is missing {name}")
        _backup_private(path, directory=False)
    manifest_path = directory / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_bytes())
    except (OSError, ValueError, RecursionError):
        raise RuntimeError("Backup manifest is invalid") from None
    require(isinstance(manifest, dict) and type(manifest.get("schema")) is int
            and manifest["schema"] == BACKUP_SCHEMA and manifest.get("id") == backup_id
            and isinstance(manifest.get("createdAt"), str)
            and isinstance(manifest.get("reason"), str)
            and isinstance(manifest.get("components"), dict)
            and isinstance(manifest.get("images"), list)
            and isinstance(manifest.get("releases"), dict)
            and isinstance(manifest.get("worker"), dict)
            and isinstance(manifest.get("engine"), dict),
            "Backup manifest has an unsupported schema")
    checksums = {}
    try:
        lines = (directory / "SHA256SUMS").read_text().splitlines()
    except (OSError, UnicodeError):
        raise RuntimeError("Backup checksums are unreadable") from None
    for line in lines:
        if not line.strip():
            continue
        match = CHECKSUM.fullmatch(line)
        require(match is not None, "Backup checksum file is invalid")
        name, value = match.group(2), match.group(1)
        require(name not in checksums and name not in (".", ".."),
                "Backup checksum file has duplicate or unsafe names")
        checksums[name] = value
    actual_names = set()
    for item in directory.iterdir():
        require(not item.is_symlink() and item.is_file(), "Backup contains an unexpected entry")
        _backup_private(item, directory=False)
        actual_names.add(item.name)
    require(actual_names == set(checksums) | {"SHA256SUMS"},
            "Backup files do not match SHA256SUMS")
    require((METADATA - {"SHA256SUMS"}).issubset(checksums), "SHA256SUMS is incomplete")
    for name, value in checksums.items():
        require(_sha256_file(directory / name) == value, "Backup checksum mismatch")
    component_files = set()
    for name, record in manifest["components"].items():
        require(isinstance(name, str) and isinstance(record, dict)
                and isinstance(record.get("file"), str)
                and record["file"] not in component_files
                and isinstance(record.get("size"), int) and record["size"] >= 0
                and isinstance(record.get("sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", record["sha256"]),
                "Backup component metadata is invalid")
        filename = record["file"]
        require("/" not in filename and filename not in METADATA, "Unsafe backup component name")
        require(filename in checksums and checksums[filename] == record["sha256"],
                "Backup component checksum is inconsistent")
        path = directory / filename
        require(path.stat().st_size == record["size"], "Backup component size differs")
        component_files.add(filename)
        if filename.startswith("images.tar"):
            _verify_image_tar(path, manifest["images"])
        else:
            _verify_tree_archive(path, require_root=filename in VOLUME_HELPERS)
    require(component_files.issubset(actual_names), "Backup component file is missing")
    require(set(checksums) == component_files | (METADATA - {"SHA256SUMS"}),
            "Backup checksum file has unexpected entries")
    images = manifest["images"]
    require(all(isinstance(record, dict)
                and isinstance(record.get("id"), str)
                and re.fullmatch(r"sha256:[0-9a-f]{64}", record["id"])
                and isinstance(record.get("tags"), list)
                and all(isinstance(tag, str) for tag in record["tags"]) for record in images),
            "Backup image inventory is invalid")
    releases = manifest["releases"]
    for name in ("current", "previous"):
        revision = releases.get(name)
        require(revision is None or isinstance(revision, str) and re.fullmatch(SHA, revision),
                "Backup release pointer is invalid")
    worker = manifest["worker"]
    require(isinstance(worker.get("present"), bool), "Backup worker record is invalid")
    if worker.get("present"):
        require(isinstance(worker.get("box"), str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", worker["box"])
                and isinstance(worker.get("volume"), str)
                and isinstance(worker.get("volumeLabels"), dict)
                and isinstance(worker.get("machine"), str)
                and isinstance(worker.get("image"), str)
                and re.fullmatch(r"sha256:[0-9a-f]{64}", worker["image"])
                and isinstance(worker.get("name"), str)
                and isinstance(worker.get("volumePresent", True), bool),
                "Backup worker record is incomplete")
        if worker.get("volumePresent", True):
            require("worker-home.tar.gz" in component_files, "Backup is missing the worker home")
    engine = manifest["engine"]
    require(isinstance(engine.get("present"), bool), "Backup engine record is invalid")
    require(type(engine.get("volumeIncluded", True)) is bool,
            "Backup engine volume inclusion flag is invalid")
    volume_included = engine.get("volumeIncluded", True)
    if engine.get("volume"):
        require(isinstance(engine.get("volumeLabels"), dict),
                "Backup engine volume labels are invalid")
        if volume_included:
            require("engine-data.tar.gz" in component_files, "Backup is missing the engine volume")
        else:
            require(isinstance(engine.get("volumeSkipped"), str)
                    and engine["volumeSkipped"],
                    "Skipped engine volume is missing its reason")
            require("engine-data.tar.gz" not in component_files,
                    "Skipped engine volume has an archive")
    else:
        require(not volume_included, "Backup engine volume metadata is invalid")
    include_images = manifest.get("includeImages", True)
    require(type(include_images) is bool, "Backup includeImages flag is invalid")
    require(type(manifest.get("automatic", False)) is bool,
            "Backup automatic flag is invalid")
    excludes = manifest.get("excludes", {})
    require(isinstance(excludes, dict) and set(excludes) <= {"data", "workerHome"},
            "Backup exclusions are invalid")
    for patterns in excludes.values():
        require(isinstance(patterns, list), "Backup exclusions are invalid")
        _validate_excludes(patterns)
    if images:
        if include_images:
            require(any(name.startswith("images.tar") for name in component_files),
                    "Backup is missing image archives")
        else:
            require(not any(name.startswith("images.tar") for name in component_files),
                    "Backup has unexpected image archives")
    return manifest


def _prune_automatic_backups(backups, *, keep=AUTO_BACKUP_KEEP, current_id=None):
    candidates = []
    for path in backups.iterdir():
        if path.name.startswith(".") or not path.is_dir() or path.is_symlink():
            continue
        if not BACKUP_ID.fullmatch(path.name):
            continue
        try:
            _backup_private(path, directory=True)
            manifest_path = path / "manifest.json"
            _backup_private(manifest_path, directory=False)
            manifest = json.loads(manifest_path.read_text())
            if isinstance(manifest, dict) and manifest.get("automatic") is True:
                candidates.append(path)
        except (OSError, ValueError, RuntimeError, SystemExit):
            continue
    candidates.sort(key=lambda item: item.name, reverse=True)
    kept = set()
    if current_id in {path.name for path in candidates}:
        kept.add(current_id)
    for path in candidates:
        if len(kept) >= keep:
            break
        kept.add(path.name)
    pruned = []
    for path in sorted(candidates, key=lambda item: item.name):
        if path.name in kept:
            continue
        size = sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
        shutil.rmtree(path)
        pruned.append((path.name, size))
        print(f"Pruned automatic backup {path.name} ({size / (1024 * 1024):.1f} MiB)", flush=True)
    return pruned


def _create_backup(root, *, reason, sha, check_healthy=True, verify_services=True,
                   id_override=None, include_images=False, automatic=False):
    reason = _backup_reason(reason)
    require(re.fullmatch(SHA, sha), "Invalid backup revision")
    _load_box_id(root)
    live = _backup_inventory(root)
    worker, box = worker_id(allow_stopped=True)
    bb_running = "bb" in live and live["bb"]["State"]["Running"]
    if bb_running and check_healthy:
        if "bb-security" in live and live["bb-security"]["State"]["Running"]:
            docker("exec", "bb-security", "/entrypoint.sh", "check")
        check_auth()
        idle()
    worker_record = _worker_record(root, worker, box, live, strict=check_healthy)
    engine_record = dict(_engine_record(live))
    images = _collect_images(root, live, worker)
    helper_image = ((worker_record.get("image") if worker_record.get("present") else None)
                    or (engine_record.get("image") if engine_record.get("present") else None)
                    or (live.get("bb") or {}).get("Image"))
    engine_record["volumeIncluded"] = False
    engine_record["volumeSkipped"] = "volume absent"
    if engine_record.get("volume"):
        require(helper_image, "No image is available to inspect the backup engine volume")
        if _engine_volume_has_workloads(engine_record["volume"], helper_image):
            engine_record["volumeIncluded"] = True
            engine_record["volumeSkipped"] = None
        else:
            engine_record["volumeSkipped"] = "no containers or volumes"
    estimate = _backup_estimate(root, images, worker_record, engine_record, helper_image,
                                include_images=include_images)
    projected_mib = estimate / (1024 * 1024)
    print(
        "Backup projected payload: "
        f"{projected_mib:.1f} MiB; image archives: "
        f"{'included' if include_images else 'skipped'}; engine volume: "
        f"{'included' if engine_record['volumeIncluded'] else 'skipped (' + engine_record['volumeSkipped'] + ')'}; "
        "expected stopped-service downtime: consistent capture only "
        "(compression, image saves and verification run after restart)",
        flush=True)
    free = shutil.disk_usage(root).free
    require(free >= estimate + 16 * 1024**2,
            "Need more free space on the deployment volume for the backup")
    backups = _backups_directory(root, create=True)
    base = id_override or (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + reason)
    final_id = _unique_backup_id(backups, base)
    final = backups / final_id
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=backups))
    staging.chmod(0o700)
    worker_running = bool(worker and inspect(worker)["State"].get("Running"))
    engine_running = bool("engine" in live and live["engine"]["State"].get("Running")
                          and engine_record["volumeIncluded"])
    stopped = {"worker": False, "engine": False, "controller": False}
    published = False
    services_restarted = False
    _validate_excludes(WORKER_HOME_EXCLUDES)
    _validate_excludes(DATA_BACKUP_EXCLUDES)
    downtime_start = time.monotonic()
    try:
        try:
            observed_release = _pointer_safe(root, "current") if worker_record["present"] else None
            compatibility = _observe_bb_box_source(root, observed_release, bb_running=bb_running)
            if observed_release != _pointer_safe(root, "current"):
                compatibility = "unknown"
            if worker_running:
                if bb_running:
                    docker("exec", "bb", "bb", "box", "stop", box, "--machine", timeout=600)
                else:
                    docker("stop", worker, timeout=120)
                stopped["worker"] = True
                _require_stopped(inspect(worker), "worker")
            if engine_running:
                docker("stop", "bb-engine", timeout=120)
                stopped["engine"] = True
                _require_stopped(inspect("bb-engine"), "engine")
            if bb_running:
                docker("stop", "bb", timeout=120)
                stopped["controller"] = True
                _require_stopped(inspect("bb"), "controller")

            components = {}
            pending = []

            def record_component(name, filename, size, digest_value):
                components[name] = {"file": filename, "size": size, "sha256": digest_value}

            def add_tree(name, filename, members, excludes=()):
                raw = staging / (name + ".tar")
                _host_tar_create(root, raw, members, excludes)
                pending.append((name, filename, raw, False))

            if worker_record.get("present") and worker_record.get("volumePresent", True):
                require(helper_image, "No image is available for the worker volume helper")
                raw = staging / "worker-home.tar"
                _volume_capture(worker_record["volume"], helper_image, raw, staging,
                                WORKER_HOME_EXCLUDES)
                pending.append(("worker_home", "worker-home.tar.gz", raw, True))
            if engine_record.get("volume") and engine_record["volumeIncluded"]:
                require(helper_image, "No image is available for the engine volume helper")
                raw = staging / "engine-data.tar"
                _volume_capture(engine_record["volume"], helper_image, raw, staging)
                pending.append(("engine_volume", "engine-data.tar.gz", raw, True))
            if (root / "data").is_dir() and not (root / "data").is_symlink():
                add_tree("data", "data.tar.gz", ["data"],
                         tuple("data/" + pattern for pattern in DATA_BACKUP_EXCLUDES))
            if (root / "config").is_dir() and not (root / "config").is_symlink():
                add_tree("config", "config.tar.gz", ["config"])
            tls_members = [name for name in ("engine/server", "engine/issuer")
                           if (root / name).exists() or (root / name).is_symlink()]
            if tls_members:
                add_tree("engine_tls", "engine.tar.gz", tls_members)
            release_members = [name for name in ("releases", "current", "previous")
                               if (root / name).exists() or (root / name).is_symlink()]
            if release_members:
                add_tree("releases", "releases.tar.gz", release_members)
            current = _pointer_safe(root, "current")
            previous = _pointer_safe(root, "previous")

            # Restart before the expensive compression/validation pass so
            # downtime covers only consistent capture and stopped-volume checks.
            restart_error = None
            try:
                _start_runtime(
                    worker_record, engine_record,
                    start_controller=stopped["controller"], start_worker=stopped["worker"],
                    start_engine=stopped["engine"],
                    verify_services=bool(verify_services and (bb_running or "bb" in live)),
                    strict=verify_services, ensure_loaders=False)
            except BaseException as error:
                restart_error = error
                try:
                    _start_runtime(
                        worker_record, engine_record,
                        start_controller=stopped["controller"], start_worker=stopped["worker"],
                        start_engine=stopped["engine"], verify_services=False,
                        strict=False, ensure_loaders=False)
                except BaseException as restart_failure:
                    restart_error = RuntimeError(
                        f"{error}; service restart failed: {restart_failure}")
            services_restarted = True
            downtime = time.monotonic() - downtime_start if any(stopped.values()) else 0.0

            for name, filename, raw, require_root in pending:
                path = staging / filename
                _compress_file(raw, path)
                _verify_tree_archive(path, require_root=require_root)
                record_component(name, filename, path.stat().st_size, _sha256_file(path))
            if include_images and images:
                image_path = staging / "images.tar"
                references = []
                for record in images:
                    for reference in (record["tags"] or [record["id"]]):
                        if reference not in references:
                            references.append(reference)
                docker("save", "-o", str(image_path), *references, timeout=1800)
                image_path.chmod(0o600)
                compressed_path = staging / "images.tar.gz"
                _compress_file(image_path, compressed_path)
                _verify_image_tar(compressed_path, images)
                record_component("images", "images.tar.gz", compressed_path.stat().st_size,
                                 _sha256_file(compressed_path))

            manifest = {
                "schema": BACKUP_SCHEMA,
                "id": final_id,
                "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "reason": reason,
                "automatic": automatic,
                "revision": sha,
                "includeImages": include_images,
                "excludes": {"data": list(DATA_BACKUP_EXCLUDES),
                             "workerHome": list(WORKER_HOME_EXCLUDES)},
                "components": components,
                "images": [{key: record[key] for key in ("id", "tags", "sources")}
                           for record in images],
                "releases": {"current": current, "previous": previous},
                "sources": {
                    "root": str(root),
                    "data": "data/" if (root / "data").is_dir() else None,
                    "config": "config/" if (root / "config").is_dir() else None,
                    "engineTls": tls_members,
                    "releases": release_members,
                },
                "worker": worker_record,
                "engine": engine_record,
            }
            if worker_record["present"] and current:
                manifest["bbBoxCompatibility"] = {
                    "release": current,
                    "status": compatibility if current == observed_release else "unknown",
                }
            manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
            _write_private(staging / "manifest.json", manifest_bytes)
            compatibility_record = manifest.get("bbBoxCompatibility")
            restricted = not _restore_source_matches(manifest)
            restore_text = f"# Restore backup {final_id}\n\n"
            if compatibility_record:
                source_summary = (f"BB Box source compatibility for {current}: "
                                  f"{compatibility_record['status']}.")
                restore_text += source_summary + "\n\n"
            if restricted:
                restore_text += ("Manual recovery only. Preserve this backup and the recorded "
                                 "images for private review.\n\n")
            else:
                restore_text += (
                    "A full restore discards every change made after this backup. Confirm the backup ID,\n"
                    "stop new work and keep the backup directory private before proceeding.\n\n"
                    "Run this from the reviewed checkout with the BB Box source check.\n\n"
                    "```sh\n"
                    f"DEPLOY_HOST=<ssh-host> DEPLOY_ROOT=<deployment-root> python3 scripts/deploy.py restore {final_id}\n"
                    "```\n\n"
                    "Restore order is security and policy loaders, controller, worker through BB Box, then\n"
                    "the development engine. The current broken state is preserved in a private\n"
                    "pre-restore snapshot under the deployment root's backups/ directory first. Excluded\n"
                    "live worker-home paths are preserved and merged back. If image archives were skipped,\n"
                    "the restore requires the recorded images to remain in the local Docker daemon.\n\n")
            restore_text += (
                f"Backup ID: {final_id}\n"
                f"Created: {manifest['createdAt']}\n"
                f"Revision: {sha}\n"
            )
            _write_private(staging / "RESTORE.md", restore_text.encode())
            names = set(entry["file"] for entry in components.values())
            names.update(METADATA - {"SHA256SUMS"})
            _write_private(staging / "SHA256SUMS", _checksum_text(staging, names))
            _validate_backup(staging, final_id)
            _fsync_backup_files(staging)
            os.rename(staging, final)
            _fsync_directory(backups)
            published = True
            pruned = (_prune_automatic_backups(backups, current_id=final_id)
                      if automatic else [])
            total_size = sum(path.stat().st_size for path in final.rglob("*") if path.is_file())
            pruned_text = ("; pruned " + ", ".join(name for name, _ in pruned)) if pruned else ""
            print(
                f"Backup {final_id}: size {total_size / (1024 * 1024):.1f} MiB "
                f"(projected payload {projected_mib:.1f} MiB); image archives: "
                f"{'included' if include_images else 'skipped'}; services stopped "
                f"{downtime:.1f}s{pruned_text}",
                flush=True)
            if compatibility_record:
                print(source_summary + (" Manual recovery only." if restricted else ""), flush=True)
            if restart_error is not None:
                raise RuntimeError(
                    f"Backup {final_id} was verified, but services did not restart cleanly: "
                    + str(restart_error))
            return final_id
        except BaseException as error:
            restart_failure = None
            if any(stopped.values()) and not services_restarted:
                try:
                    _start_runtime(
                        worker_record, engine_record,
                        start_controller=stopped["controller"], start_worker=stopped["worker"],
                        start_engine=stopped["engine"], verify_services=False,
                        strict=False, ensure_loaders=False)
                except BaseException as failure:
                    restart_failure = failure
            if restart_failure is not None:
                detail = str(error) or type(error).__name__
                raise RuntimeError(
                    f"Backup failed and not all stopped services restarted: {restart_failure} "
                    f"(original failure: {detail})") from None
            raise
    finally:
        if not published:
            shutil.rmtree(staging, ignore_errors=True)


def _swap_directory(root, new_path, name):
    current = root / name
    old = root / ("." + name + "-restore-old-" + os.urandom(4).hex())
    if current.exists() or current.is_symlink():
        require(not current.is_symlink() and current.is_dir(), f"Unexpected existing {name} path")
        os.rename(current, old)
    try:
        os.rename(new_path, current)
        _fsync_directory(root)
    except BaseException:
        if old.exists() and not current.exists():
            os.rename(old, current)
        raise
    if old.exists():
        shutil.rmtree(old)


def _set_pointer(root, name, revision):
    link = root / name
    if revision is None:
        if link.is_symlink():
            link.unlink()
            _fsync_directory(root)
        else:
            require(not link.exists(), f"Unexpected existing {name} path")
        return
    require(not link.exists() or link.is_symlink(), f"Unexpected existing {name} path")
    temporary = root / ("." + name + "-link-" + os.urandom(4).hex())
    if temporary.exists() or temporary.is_symlink():
        temporary.unlink()
    temporary.symlink_to("releases/" + revision)
    try:
        os.replace(temporary, link)
    finally:
        if temporary.is_symlink():
            temporary.unlink()
    _fsync_directory(root)


def _restore_tree(root, archive, top):
    staging = Path(tempfile.mkdtemp(prefix=".restore-tree-", dir=root))
    try:
        _extract_host_archive(archive, staging)
        new = staging / top
        require(new.is_dir() and not new.is_symlink(),
                f"Backup is missing the {top} tree")
        _swap_directory(root, new, top)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _restore_releases(root, manifest, archive):
    staging = Path(tempfile.mkdtemp(prefix=".restore-releases-", dir=root))
    try:
        _extract_host_archive(archive, staging)
        new = staging / "releases"
        require(new.is_dir() and not new.is_symlink(), "Backup is missing releases")
        for name in ("current", "previous"):
            revision = manifest["releases"].get(name)
            if revision:
                require((new / revision).is_dir() and not (new / revision).is_symlink()
                        and (new / (revision + ".json")).is_file()
                        and not (new / (revision + ".json")).is_symlink(),
                        "Backup release tree or metadata is missing")
        _swap_directory(root, new, "releases")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    for name in ("current", "previous"):
        _set_pointer(root, name, manifest["releases"].get(name))


def _restore_images(manifest, archive):
    if archive is not None:
        docker("load", "-i", str(archive), timeout=1800)
    for record in manifest["images"]:
        image = record["id"]
        try:
            actual = docker("image", "inspect", "--format", "{{.Id}}", image)
        except RuntimeError:
            raise RuntimeError(
                f"Restore requires local image {image}; image archives were not included "
                "in this backup") from None
        require(actual == image, "Restored image does not match the backup")
        for tag in record.get("tags", []):
            docker("image", "tag", image, tag, timeout=120)


def _restore_volume(volume, labels, image, archive, staging, exclude_patterns=()):
    require(isinstance(image, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", image),
            "Backup has no image for volume extraction")
    require(image_id(image) == image, "Backup volume helper image is unavailable")
    _validate_excludes(exclude_patterns)
    info = _volume_metadata(volume)
    preserved = None
    preserved_manifest = {}
    if info is None:
        arguments = ["volume", "create"]
        for key, value in sorted(labels.items()):
            arguments.extend(("--label", f"{key}={value}"))
        arguments.append(volume)
        docker(*arguments, timeout=120)
        info = _volume_metadata(volume)
        require(info is not None, "Could not create the restored volume")
    else:
        require(all((info.get("Labels") or {}).get(key) == value
                    for key, value in labels.items()),
                "Volume labels differ from the backup")
        if exclude_patterns:
            preserved_file = staging / (Path(volume).name + "-excluded.tar")
            preserved = _preserve_excluded_volume_paths(
                volume, image, exclude_patterns, preserved_file)
            if preserved is not None:
                preserved_manifest = _archive_manifest(preserved, require_root=False)
    script = ("set -eu\n"
              "find . -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +\n"
              "tar -xzf - --numeric-owner --same-owner --delay-directory-restore "
              "--xattrs --xattrs-include='*' --acls\n"
              "sync -f .\n")
    with archive.open("rb") as stream:
        _volume_helper(volume, image, read_only=False, script=script, stdin_file=stream)
    if preserved is not None:
        restore_preserved = ("set -eu\n"
                             "tar -xf - --numeric-owner --same-owner --delay-directory-restore "
                             "--xattrs --xattrs-include='*' --acls\n"
                             "sync -f .\n")
        with preserved.open("rb") as stream:
            _volume_helper(volume, image, read_only=False, script=restore_preserved,
                           stdin_file=stream)
    expected = _archive_manifest(archive, require_root=True)
    combined = dict(expected)
    combined.update(preserved_manifest)
    with tempfile.TemporaryFile(dir=staging) as readback:
        _volume_helper(volume, image, read_only=True,
                       script=("exec tar -czf - --format=pax --numeric-owner "
                               "--xattrs --xattrs-include='*' --acls ."),
                       stdout_file=readback)
        readback.seek(0)
        entries, anchors = _read_archive(readback, require_root=True)
        actual = _manifest(entries, anchors)
    require(_matches_restore(combined, actual), "Restored volume does not match the backup")


def _check_restore_targets(manifest):
    worker = manifest["worker"]
    if worker.get("present"):
        info = _volume_metadata(worker["volume"])
        if info is not None:
            require(all((info.get("Labels") or {}).get(key) == value
                        for key, value in worker["volumeLabels"].items()),
                    "Worker home volume labels differ from the backup")
    engine = manifest["engine"]
    if engine.get("volume") and engine.get("volumeIncluded", True):
        info = _volume_metadata(engine["volume"])
        if info is not None:
            require(all((info.get("Labels") or {}).get(key) == value
                        for key, value in engine["volumeLabels"].items()),
                    "Engine volume labels differ from the backup")


def _restore_release_containers(root, manifest, worker_record):
    revision = manifest["releases"].get("current")
    require(isinstance(revision, str) and re.fullmatch(SHA, revision),
            "Restore requires a current release for container replacement")
    target = root / "releases" / revision
    require(target.is_dir() and not target.is_symlink()
            and (target / "docker-compose.yaml").is_file(),
            "Restored release tree is incomplete")
    env = environment(root)
    box_id = manifest["worker"].get("box") if manifest["worker"].get("present") else None
    if manifest["worker"].get("present"):
        worker_id_value = worker_record.get("container") or manifest["worker"].get("container")
        require(isinstance(worker_id_value, str) and CONTAINER_ID_FULL.fullmatch(worker_id_value),
                "Restored backup has no worker container identity")
        image = manifest["worker"]["image"]
        codex = codex_target(target, retained=True)
        check_codex(codex, worker_id_value, box_id, replacement_image=image)
        os.environ["BB_BOX_ID"] = box_id
    engine_enabled = "bb-engine" in env
    require(not manifest["engine"].get("present") or engine_enabled,
            "Restored engine configuration is missing")
    network_id = bridge()
    require(not engine_enabled or network_id, "Restored engine requires the bb_default network")
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        scratch = Path(temporary)
        network_flags = []
        if "bb_default" in docker("network", "ls", "--format", "{{.Name}}").splitlines():
            network = scratch / "network.json"
            network.write_text(json.dumps({
                "networks": {"default": {"name": "bb_default", "external": True}}}))
            network_flags = ["-f", str(network)]
        engine_flags = []
        if engine_enabled:
            volume = scratch / "volume.json"
            volume.write_text(json.dumps({
                "volumes": {"data": {"name": "bb-engine_data", "external": True}}}))
            engine_flags = ["-f", str(volume)]

        def compose(project, cwd, *args):
            flags = ["-p", project, "--env-file", env.get(project, os.devnull),
                     "-f", "docker-compose.yaml"]
            flags.extend(network_flags if project == "bb" else engine_flags)
            print(project, *args, flush=True)
            return docker("compose", *flags, *args, cwd=cwd, timeout=1800)

        compose("bb", target, "up", "-d", "--wait", "--no-build", "--no-deps",
                "--force-recreate", "bb-security")
        if engine_enabled:
            compose("bb-engine", target / "engine", "up", "-d", "--wait", "--no-build",
                    "--no-deps", "--force-recreate", "policy")
        compose("bb", target, "up", "-d", "--wait", "--no-build", "--no-deps",
                "--force-recreate", "bb")
        _wait_controller_health()
        if manifest["worker"].get("present"):
            _wait_box_cli()

        worker = dict(worker_record)
        if manifest["worker"].get("present"):
            boxes = release_module(target, "box")
            tags = [tag for record in manifest["images"] if record["id"] == image
                    for tag in record.get("tags", [])]
            if tags:
                tag = tags[0]
                require(image_id(tag) == image,
                        "Restored worker image tag differs from manifest")
            else:
                tag = "bb-deploy/worker:restore-" + image.split(":", 1)[1][:12]
                docker("image", "tag", image, tag, timeout=120)
            expected_policy = browser_profile(target)
            managed, reserve = worker_options(env, target, True)
            require(managed, "Restored worker must remain managed")
            machine = manifest["worker"].get("machine") or worker_record.get("machine") or ""
            check_codex(codex, worker_id_value, box_id, replacement_image=image)
            new_worker, new_box, new_machine = apply_retained_worker(
                boxes, target, tag, image, worker_id_value, box_id, machine,
                reserve=reserve, recovering=True,
                expected_seccomp=expected_policy)
            require(new_box == manifest["worker"]["box"]
                    and new_machine == manifest["worker"]["machine"],
                    "Restored worker identity differs from the backup")
            check_codex(codex, new_worker, new_box, final=True)
            worker.update(container=new_worker, box=new_box, machine=new_machine, present=True)

        if engine_enabled and manifest["engine"].get("present"):
            compose("bb-engine", target / "engine", "up", "-d", "--wait", "--no-build",
                    "--no-deps", "--force-recreate", "engine")
            for attempt in range(61):
                try:
                    if inspect("bb-engine")["State"]["Health"]["Status"] == "healthy":
                        break
                except (RuntimeError, KeyError, TypeError):
                    pass
                if attempt == 60:
                    raise RuntimeError("Timed out waiting for the restored engine")
                time.sleep(2)

    verify(worker.get("container") if manifest["worker"].get("present") else None,
           bool(manifest["engine"].get("present") and engine_enabled))
    return worker


SQLITE_INTEGRITY = r"""
const fs = require("node:fs");
const path = require("node:path");
let Database;
for (const candidate of [
  "/opt/bb/node_modules/better-sqlite3",
  "/usr/local/lib/node_modules/bb-app/node_modules/better-sqlite3",
]) {
  try { Database = require(candidate); break; } catch (error) {}
}
if (!Database) throw new Error("better-sqlite3 is unavailable");
function walk(dir, found) {
  let entries;
  try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch (error) { return found; }
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full, found);
    else if (entry.isFile() && entry.name.endsWith(".db")) found.push(full);
  }
  return found;
}
const files = walk("/home/node/.bb", []);
if (files.length === 0) throw new Error("No controller database found");
for (const file of files) {
  const db = new Database(file, { readonly: true });
  try {
    const rows = db.pragma("integrity_check");
    const ok = Array.isArray(rows) && rows.length === 1 && rows[0].integrity_check === "ok";
    if (!ok) throw new Error("SQLite integrity check failed");
  } finally { db.close(); }
}
"""


def _sqlite_integrity():
    docker("exec", "bb", "node", "-e", SQLITE_INTEGRITY, timeout=120)


def _emergency_stop():
    try:
        names = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
    except RuntimeError:
        return
    order = []
    if "bb" in names and _container_running("bb"):
        try:
            worker = worker_id(allow_stopped=True)[0]
            box = worker_id(allow_stopped=True)[1]
            if worker and _container_running(worker):
                docker("exec", "bb", "bb", "box", "stop", box, "--machine", timeout=600)
        except (RuntimeError, SystemExit):
            pass
    for name in list(NAMES.values()):
        if name in ("bb", "bb-setup") or name not in names:
            continue
        try:
            if _container_running(name):
                docker("stop", name, timeout=120)
        except RuntimeError:
            pass
    try:
        if "bb" in names and _container_running("bb"):
            docker("stop", "bb", timeout=120)
    except RuntimeError:
        pass
    try:
        for candidate in docker("ps", "-aq", "--no-trunc", "--filter", "label=bbbox.box").splitlines():
            if candidate and _container_running(candidate):
                docker("stop", candidate, timeout=120)
    except RuntimeError:
        pass


def restore_action(root, backup_id, sha):
    require(bool(BACKUP_ID.fullmatch(backup_id)), "Invalid backup ID")
    require(re.fullmatch(SHA, sha), "Invalid restore revision")
    backups = _backups_directory(root, create=False)
    directory = backups / backup_id
    manifest = _validate_backup(directory, backup_id)
    require(_restore_source_matches(manifest),
            "Backup does not prove a BB Box source match for its current release. Manual recovery only.")
    total = sum(record["size"] for record in manifest["components"].values())
    require(shutil.disk_usage(root).free >= total * 2 + 16 * 1024**2,
            "Need more free space on the deployment volume for restore and its snapshot")
    components = {record["file"]: directory / record["file"]
                  for record in manifest["components"].values()}
    require("data.tar.gz" in components, "Backup is missing controller data")
    print(f"WARNING: A full restore of {backup_id} discards all changes made after that backup.",
          flush=True)
    snapshot_base = (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
                     + "-pre-restore-" + backup_id)
    snapshot_id = _create_backup(
        root, reason="pre-restore", sha=sha, check_healthy=False,
        verify_services=False, id_override=snapshot_base, automatic=False,
        include_images=False)
    snapshot_path = str(root / "backups" / snapshot_id)
    print(f"Preserved current state in backups/{snapshot_id}", flush=True)
    try:
        _load_box_id(root)
        live = _backup_inventory(root)
        worker, box = worker_id(allow_stopped=True)
        worker_record = (_worker_record(root, worker, box, live, strict=False)
                         if worker else {"present": False})
        if manifest["worker"].get("present"):
            require(worker_record.get("present")
                    and worker_record["box"] == manifest["worker"]["box"]
                    and worker_record["volume"] == manifest["worker"]["volume"],
                    "Stopped worker identity or home mount differs from the backup")
        engine_record = _engine_record(live)
        bb_running = "bb" in live and live["bb"]["State"]["Running"]
        worker_running = bool(worker and inspect(worker)["State"].get("Running"))
        engine_running = bool("engine" in live and live["engine"]["State"].get("Running"))
        if worker_running:
            if bb_running:
                docker("exec", "bb", "bb", "box", "stop", box, "--machine", timeout=600)
            else:
                docker("stop", worker, timeout=120)
            _require_stopped(inspect(worker), "worker")
        if engine_running:
            docker("stop", "bb-engine", timeout=120)
            _require_stopped(inspect("bb-engine"), "engine")
        if bb_running:
            docker("stop", "bb", timeout=120)
            _require_stopped(inspect("bb"), "controller")
        _check_restore_targets(manifest)

        # Restore order: images, releases and pointers, config/TLS, data, then volumes.
        _restore_images(manifest, components.get("images.tar.gz"))
        if "releases.tar.gz" in components:
            _restore_releases(root, manifest, components["releases.tar.gz"])
        else:
            for name in ("current", "previous"):
                _set_pointer(root, name, None)
            if (root / "releases").is_dir():
                shutil.rmtree(root / "releases")
        if "config.tar.gz" in components:
            _restore_tree(root, components["config.tar.gz"], "config")
        elif (root / "config").is_dir():
            shutil.rmtree(root / "config")
        if "engine.tar.gz" in components:
            _restore_tree(root, components["engine.tar.gz"], "engine")
        elif (root / "engine").is_dir():
            shutil.rmtree(root / "engine")
        _restore_tree(root, components["data.tar.gz"], "data")

        volume_staging = Path(tempfile.mkdtemp(prefix=".restore-volume-", dir=root))
        try:
            if manifest["worker"].get("present") and manifest["worker"].get("volumePresent", True):
                worker_excludes = manifest.get("excludes", {}).get("workerHome", [])
                _restore_volume(manifest["worker"]["volume"], manifest["worker"]["volumeLabels"],
                                manifest["worker"]["image"], components["worker-home.tar.gz"],
                                volume_staging, exclude_patterns=worker_excludes)
            if (manifest["engine"].get("volume")
                    and manifest["engine"].get("volumeIncluded", True)):
                helper = (manifest["worker"].get("image")
                          or manifest["engine"].get("image")
                          or (manifest["images"][0]["id"] if manifest["images"] else None))
                _restore_volume(manifest["engine"]["volume"], manifest["engine"]["volumeLabels"],
                                helper, components["engine-data.tar.gz"], volume_staging)
        finally:
            shutil.rmtree(volume_staging, ignore_errors=True)

        if manifest["releases"].get("current"):
            start_worker = _restore_release_containers(root, manifest, worker_record)
        else:
            start_worker = dict(worker_record)
            if manifest["worker"].get("present"):
                start_worker.update({
                    "present": True,
                    "machine": manifest["worker"]["machine"],
                    "name": manifest["worker"]["name"],
                    "box": manifest["worker"]["box"],
                    "container": worker_record.get("container") or manifest["worker"].get("container"),
                })
            else:
                start_worker["present"] = False
            start_engine = dict(engine_record)
            start_engine["present"] = bool(manifest["engine"].get("present"))
            _start_runtime(
                start_worker, start_engine, start_controller=True,
                start_worker=bool(manifest["worker"].get("present")),
                start_engine=bool(manifest["engine"].get("present")),
                verify_services=True, ensure_loaders=True, strict=True,
                machine_expected=(manifest["worker"].get("machine", "")
                                  if manifest["worker"].get("present") else ""))

        _sqlite_integrity()
        if manifest["worker"].get("present"):
            current_worker = start_worker.get("container")
            item = inspect(current_worker)
            require(item["State"].get("Running") is True, "Restored worker is not running")
            labels = item["Config"]["Labels"]
            require(labels.get("bbbox.box") == manifest["worker"]["box"],
                    "Restored worker identity differs from the backup")
            homes = [mount for mount in item.get("Mounts", [])
                     if mount.get("Destination") == "/home/box"]
            require(len(homes) == 1 and homes[0].get("Type") == "volume"
                    and homes[0].get("Name") == manifest["worker"]["volume"]
                    and homes[0].get("RW") is True,
                    "Restored worker home mount differs from the backup")
            volume = _volume_metadata(manifest["worker"]["volume"])
            require(volume is not None
                    and all((volume.get("Labels") or {}).get(key) == value
                            for key, value in manifest["worker"]["volumeLabels"].items()),
                    "Restored worker home volume labels differ from the backup")
            seen = _wait_worker_connected(manifest["worker"]["box"],
                                          manifest["worker"]["name"],
                                          manifest["worker"]["machine"])
            require(seen == manifest["worker"]["machine"],
                    "Restored BB machine identity differs from the backup")
        if manifest["engine"].get("present"):
            require(_container_running("bb-engine"), "Restored engine is not running")
        check_auth()
        print(f"Restored {backup_id}", flush=True)
        print(f"Preserved previous state in {snapshot_path}", flush=True)
        return snapshot_id
    except BaseException as error:
        _emergency_stop()
        message = str(error) if isinstance(error, RuntimeError) else type(error).__name__
        raise RuntimeError(
            f"Restore failed; previous state is preserved in {snapshot_path}, "
            f"backup {backup_id} remains intact. Manual recovery required: {message}") from None


def backup_action(root, sha, reason, include_images=False):
    require(re.fullmatch(SHA, sha), "Invalid backup revision")
    environment(root)
    live = _backup_inventory(root)
    if "bb" in live and live["bb"]["State"]["Running"]:
        if "bb-security" in live and live["bb-security"]["State"]["Running"]:
            docker("exec", "bb-security", "/entrypoint.sh", "check")
        check_auth()
        idle()
    return _create_backup(root, reason=reason, sha=sha, check_healthy=False,
                          verify_services=True, include_images=include_images,
                          automatic=False)


def main(action, path, sha, *extra):
    os.umask(0o077)
    root = Path(path)
    require(action in ("plan", "deploy", "rollback", "recover", "status",
                       "backup", "restore")
            and re.fullmatch(SHA, sha), "Invalid action or revision")
    require(root.is_absolute() and root != Path("/") and root.resolve(strict=True) == root
            and root.is_dir() and root.stat().st_uid == os.geteuid()
            and not root.stat().st_mode & 0o077, "Expected private deployment directory")
    for child in ("data", "engine", "config", "releases", "backups"):
        require(not (root / child).is_symlink(), "Unexpected symlink in deployment root")
    if action not in ("backup", "restore"):
        require((root / "data").is_dir(), "Prepare a private data/ directory for UID 1000")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            if action == "backup":
                args = list(extra)
                include_images = False
                if args and args[-1] == "--images":
                    include_images = True
                    args.pop()
                require(len(args) <= 1, "Usage: backup [reason] [--images]")
                reason = _backup_reason(args[0]) if args else "manual"
                backup_id = backup_action(root, sha, reason, include_images)
                print(f"Backup {backup_id}", flush=True)
            elif action == "restore":
                require(len(extra) == 1, "Usage: restore BACKUP-ID")
                restore_action(root, extra[0], sha)
            else:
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
