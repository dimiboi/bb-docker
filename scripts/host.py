"""Remote half of deploy.py. Sent over SSH as python3 -c, no checkout needed."""

import fcntl
import hashlib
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


def inventory(engine):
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
            require(item["State"]["Running"], f"{name} stopped. Check manually.")
        live[service] = item
    require(engine or not {"policy", "engine"}.intersection(live),
            "Existing engine needs config/engine.env")
    return live


def worker_id():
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
            and worker["State"]["Running"] and worker["AppArmorProfile"] == "bb-box-nested-v1"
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
    sources = re.findall(r"^-A INPUT -s (\S+) .*--dport 2376 .*?-j ACCEPT", rules, re.M)
    blocked = re.findall(r"^-A OUTPUT -d (\S+) .*?-j (?:REJECT|DROP)", rules, re.M)
    start = (src / "engine/engine/start").read_text()
    defaults, = re.findall(r"for net in ([0-9./ ]+) \$EXTRA_BLOCKED_CIDRS;", start)
    expected = defaults.split() + wanted["EXTRA_BLOCKED_CIDRS"].split()
    require(sources == [wanted["BB_BRIDGE_CIDR"]] and
            set(map(ipaddress.IPv4Network, blocked)) == set(map(ipaddress.IPv4Network, expected)),
            "Engine firewall differs. Review ranges before migration.")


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
                check_firewall(src, wanted)
                if not all(key in actual for key in keys):
                    keys = ()
            for key in keys:
                if key == "BB_BOX_ID" and not actual.get(key):
                    continue
                require(actual.get(key) == wanted[key], f"Review existing {key} before migration")
        if service == "engine":
            require(mounts["/engine-tls"]["Source"] == str(root / "engine/server")
                    and not mounts["/engine-tls"]["RW"]
                    and mounts["/home/rootless/.local/share/docker"]["Name"] == "bb-engine_data"
                    and item["AppArmorProfile"] == "bb-rootless-v1", "Unexpected engine state")
            profile, = [v.split("=", 1)[1] for v in item["HostConfig"]["SecurityOpt"]
                        if v.startswith("seccomp=")]
            require(seccomp(profile) == seccomp((src / "engine/seccomp.json").read_text()),
                    "Engine seccomp change requires migration")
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


def inputs(src, model):
    # Ignore the release directory itself and files outside the build/bind inputs.
    tree = files(src)
    prefixes = {"bb": ("Dockerfile", ".dockerignore", "entrypoint.sh", "security/recover.sh",
                       "security/seccomp.json"), "bb-security": ("security/loader/",),
                "policy": ("engine/loader/", "security/loader/"), "engine": ("engine/engine/",)}
    result = {}
    for service, paths in prefixes.items():
        if service in model:
            config = [model[service]]
            if service == "bb":
                config.append(model["setup"]["build"])
            result[service] = digest([json.dumps(config, sort_keys=True).replace(str(src), "."),
                                      {p: h for p, h in tree.items() if p.startswith(paths)}])
    return result


def deploy(root, action, sha, tmp):
    releases = root / "releases"
    current, previous = (pointer(root, name) for name in ("current", "previous"))
    print(f"current {current or '-'} previous {previous or '-'}", flush=True)

    def metadata(rev):
        path = releases / (rev + ".json")
        private(path)
        record = json.loads(path.read_text())
        require(record["archive"] == digest(files(releases / rev)), "Stored release has changed")
        return record

    old = metadata(current) if current else {}
    env = environment(root)
    engine = "bb-engine" in env
    managed_engine = "engine" in old.get("images", {})
    require(not managed_engine or engine, "Managed engine needs config/engine.env")
    docker("compose", "version")
    live = inventory(engine)
    volume = engine_volume(managed_engine, live, tmp)
    worker, box = worker_id()
    network = bridge()
    fresh = "bb" not in live
    if fresh:
        require(not current and not worker and not engine and not any((root / "data").iterdir())
                and "setup" not in live, "Existing state without controller. Recover manually.")
    else:
        require(network and "bb-security" in live, "Missing controller network or loader")
    require(not engine or worker, "Enable the engine after worker provisioning")
    require(not old or old["network"] == network, "Controller network changed")
    require(not old.get("box") or old["box"] == box, "Worker identity changed")
    if action == "status":
        print("services:", *live, "worker:", "present" if worker else "absent")
        if old:
            for service in sorted(set(old["images"]) | (live.keys() - {"setup"})):
                require(live.get(service, {}).get("Image") == old["images"].get(service),
                        f"{service} image differs from current release")
            require(recovery_matches(releases / current), "Recovery script differs from current release")
        if not fresh:
            verify(worker, engine)
            print("Health checks passed")
        return

    require(shutil.disk_usage(root).free >= 2 * 1024**3, "Need 2 GiB free on deployment volume")
    rollback = action == "rollback"
    if rollback:
        require(previous, "No previous successful release")
        sha = previous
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
    if not fresh:
        check_auth()
    wanted = inputs(src, model)
    if rollback:
        require(wanted.keys() == saved["images"].keys(), "Engine topology changed. Migrate manually.")
    # Keep the controller available for thread checks until the last restart.
    changed = [s for s in ("bb-security", "policy", "engine", "bb") if s in wanted and
               (wanted[s] != old.get("inputs", {}).get(s) or s not in live or
                live[s]["Image"] != old["images"][s] or limit_mismatch(live[s], model[s]) or
                (s == "bb" and not recovery_matches(src)) or
                (rollback and saved["images"][s] != live[s]["Image"]))]
    print("Apply:", " ".join(changed) or "no service changes", flush=True)
    if changed and not fresh:
        idle()
    if action == "plan":
        return

    if not target.exists():
        releases.mkdir(exist_ok=True)
        src.rename(target)
    src = target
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
        before = {s: item["Id"] for s, item in live.items()}
        now = {s: item["Id"] for s, item in inventory(engine).items()}
        require(worker_id()[0] == worker and network == bridge() and before == now,
                "Deployment changed during build")
        if fresh:
            require(not any((root / "data").iterdir()), "BB home no longer empty")
            compose("setup", "up", "--no-build", "--no-deps", "setup")
            require(inspect("bb-setup")["State"]["ExitCode"] == 0, "Bootstrap failed")
        for s in changed:
            if not fresh and (s == changed[0] or s in ("bb", "engine")):
                idle()
            compose(s, "up", "-d", "--wait", "--no-build", "--no-deps", "--force-recreate", s)

    verify(worker, engine)
    require(recovery_matches(src), "Recovery script differs after apply")
    after = inventory(engine)
    images = {s: after[s]["Image"] for s in wanted}
    for service in wanted:
        mismatch = limit_mismatch(after[service], model[service])
        require(not mismatch, f"{service} {mismatch} differs after apply")
    final_network = bridge()
    require(worker_id()[0] == worker and final_network and (not network or network == final_network),
            "Worker/network changed")
    require(not rollback or images == saved["images"], "Rollback image mismatch")
    record = dict(archive=digest(files(src)), inputs=wanted, images=images, network=final_network,
                  box=box, firewall=firewall)
    manifest = tmp / "manifest"
    manifest.write_text(json.dumps(record))
    manifest.replace(releases / (sha + ".json"))
    if current != sha:
        for name, revision in (("previous", current), ("current", sha)):
            if revision:
                link = tmp / name
                link.symlink_to("releases/" + revision)
                link.replace(root / name)
    print("Verified", sha)


def install_openspec(root):
    environment(root)
    worker, _ = worker_id()
    require(worker, "No BB Box worker")
    # Stdin is the committed installer. Its npm and OpenSpec output carries no secrets.
    result = subprocess.run(["docker", "exec", "-i", "-u", "box", worker, "bash", "-s"], timeout=600)
    require(not result.returncode, f"OpenSpec install failed ({result.returncode})")


def main(action, path, sha):
    os.umask(0o077)
    root = Path(path)
    require(action in ("plan", "deploy", "rollback", "status", "openspec") and re.fullmatch(SHA, sha),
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
        if action == "openspec":
            return install_openspec(root)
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
