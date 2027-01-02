"""The fake git, ssh and docker that the deployment tests put on PATH.

Each test starts these hundreds of times, so this file stays small and loads no test
framework. Run directly: python3 deploy_tools.py TOOL ARGS...
"""
import json
import os
from pathlib import Path
import shlex
import sys

REPO = Path(__file__).resolve().parents[1]
TARGET = json.loads((REPO / "controller/package.json").read_text())["dependencies"]["bb-app"]
PIN = json.loads((REPO / "controller/bb-box.json").read_text())
BROWSER = {"id": "browser-automation", "source": "builtin:browser-automation", "enabled": True, "status": "running"}
DIST = "/opt/bb-box/dist"
TMPFS = "rw,nosuid,nodev,uid=1000,gid=1000,mode=0755"
WORKER = "1" * 64
SERVICES = {"bb-security": "bb-security", "setup": "bb-setup", "bb": "bb"}
TAGS = {"bb-security": "fixture/loader:1", "setup": "fixture/bb:1", "bb": "fixture/bb:1"}
WORKER_HOSTS = "/home/box/.config/gh/hosts.yml"
CONTROLLER_HOSTS = "/home/node/.config/gh/hosts.yml"


def sha256(data):
    import hashlib  # only a few commands hash, and every import is paid on each start
    return hashlib.sha256(data)


def fake_command(executable, args):
    """Simulate git inputs, SSH's argv/stdin handoff and a persistent Docker daemon."""
    work = Path(os.environ["DEPLOY_FIXTURE"])
    if executable == "git":
        if args[0] == "rev-parse":
            print((work / "revision").read_text())
        elif args[0] == "show":
            sys.stdout.write((work / args[1].split(":", 1)[1]).read_text())
        elif args[0] == "archive":
            sys.stdout.buffer.write((work / "release.tar").read_bytes())
        else:
            assert args[0] in ("status", "ls-tree"), args
        return
    if executable == "ssh":
        python, *remote = shlex.split(args[-1])
        assert python == "python3" and remote[:2] == ["-I", "-c"]
        os.execv(sys.executable, [sys.executable, *remote])

    assert executable == "docker", executable
    state_file = work / "docker.json"
    state = json.loads(state_file.read_text())
    containers, tags = state["containers"], state["tags"]
    with (work / "calls.jsonl").open("a") as log:  # Outside the state, which tests compare whole.
        log.write(json.dumps(args) + "\n")
    if args[0] == "exec" and args[1] in containers:
        assert containers[args[1]]["State"]["Running"]
    if args[:2] == ["compose", "version"]:
        return
    if args[0] == "compose":
        assert args[1:3] == ["-p", "bb"], args
        assert args[3:7:2] == ["--env-file", "-f"], args
        assert args[6] == "docker-compose.yaml" and Path(args[6]).is_file(), args
        words = args[9:] if args[7] == "-f" else args[7:]
        action, *options = words
        data = str(work / "host/data")
        assert os.environ["BB_DATA_DIR"] == data
        environment = {"BB_APP_URL": "http://bb.local",
                       "BB_BOX_ID": os.environ.get("BB_BOX_ID", "")}
        policy = Path("security/loader/policy")
        seccomp = Path("security/seccomp.json")
        if action == "config":
            if options == ["--format", "json"]:
                model = {s: {"image": tag} for s, tag in TAGS.items()}
                for service in ("bb", "setup"):
                    model[service]["volumes"] = [{"target": "/home/node", "source": data, "type": "bind"}]
                model["setup"]["build"] = {"context": str(Path.cwd())}
                model["bb-security"].update(
                    pids_limit=16, network_mode="none", read_only=True, cap_drop=["ALL"],
                    cap_add=["MAC_ADMIN"], security_opt=["no-new-privileges:true"],
                    volumes=[dict(target="/aa/.load", source="/sys/kernel/security/apparmor/.load",
                                  type="bind")])
                model["bb"].update(environment=environment, cap_drop=["ALL"],
                                   tmpfs=[DIST + ":" + TMPFS],
                                   security_opt=["no-new-privileges:true"],
                                   ports=[dict(target=38886, published="38886", host_ip="127.0.0.1")])
                print(json.dumps({"services": model}))
            else:
                assert options == ["-q"], args
            return
        service = options[-1]
        state["actions"].append(words)
        if action == "build":
            if state.get("queue_on_build"):
                state["threads"] = {"0": [{"status": "idle", "queuedWork": "waiting"}]}
            if state.get("change_on_build"):
                state["network"] = "other"
            if state.get("fail_build") == service:
                tags[TAGS[service]] = "sha256:" + "9" * 64
                state_file.write_text(json.dumps(state))
                sys.exit(1)
            tags[TAGS[service]] = "sha256:" + str(len(state["actions"])).zfill(64)
        else:
            assert action == "up" and "--no-build" in options and "--no-deps" in options, args
            if service == state["fail_up"]:
                state_file.write_text(json.dumps(state))
                sys.exit(1)
            if service == "setup":
                (Path(data) / "bootstrap").write_text("initialized")
            if service == "bb":
                state["network"] = "fixture-network"
            containers[SERVICES[service]] = {
                "Id": str(len(state["actions"])), "Image": tags[TAGS[service]],
                "HostConfig": {"PidsLimit": state.get("applied_pids", 16), "NetworkMode": "bb_default",
                               "MaskedPaths": ["/proc/kcore"], "ReadonlyPaths": ["/proc/sys"],
                               "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges=true"],
                               "PortBindings": {"38886/tcp": [dict(HostIp="127.0.0.1", HostPort="38886")]}},
                "Config": {"Labels": {"com.docker.compose.project": "bb",
                                      "com.docker.compose.service": service},
                           "Env": [f"{k}={v}" for k, v in environment.items()], "User": "node"},
                "State": {"Status": "exited" if service == "setup" else "running",
                          "Running": service != "setup", "ExitCode": 0},
                "Mounts": [{"Destination": "/home/node", "Source": data, "Type": "bind", "RW": True}],
                "NetworkSettings": {"Networks": {"bb_default": {}}},
                "policy": policy.read_text(), "seccomp": seccomp.read_text(),
                "recovery": state.get("bad_mount") or Path("security/recover.sh").read_text(),
            }
            if service == "bb-security":
                loader = containers[service]
                loader["HostConfig"].update(NetworkMode="none", ReadonlyRootfs=True,
                                            CapAdd=["CAP_MAC_ADMIN"], PortBindings={})
                loader["NetworkSettings"]["Networks"] = {"none": {}}
                loader["Mounts"] = [dict(Destination="/aa/.load", Type="bind", RW=True,
                                         Source="/sys/kernel/security/apparmor/.load")]
            if service == "bb":
                containers["bb"]["HostConfig"]["Tmpfs"] = {DIST: TMPFS}
    elif args[:2] == ["image", "ls"]:
        if args[-1] in tags:
            print(args[-1], tags[args[-1]])
    elif args[:2] == ["image", "rm"]:
        assert args[2] == "--no-prune" and args[3].startswith("bb-deploy/")
        del tags[args[-1]]
        state["actions"].append(args)
    elif args[:2] == ["image", "inspect"]:
        if len(args) >= 3 and args[2] == "--format":
            print(args[-1] if args[-1].startswith("sha256:") else tags[args[-1]])
        else:
            image_id = args[2]
            if not image_id.startswith("sha256:") and image_id not in tags:
                sys.stderr.write("Error: No such image\n")
                sys.exit(1)
            if not image_id.startswith("sha256:"):
                image_id = tags[image_id]
            repo_tags = [tag for tag, value in tags.items() if value == image_id]
            print(json.dumps([{"Id": image_id, "RepoTags": repo_tags, "Size": 1024}]))
    elif args[:2] == ["volume", "inspect"]:
        name = args[2]
        if name != "bbbox-fixture-home" or WORKER not in containers:
            sys.stderr.write("Error: no such volume\n")
            sys.exit(1)
        labels = containers[WORKER]["Config"]["Labels"]
        print(json.dumps([{"Name": name, "Labels": {
            "bbbox.box": labels["bbbox.box"], "bbbox.install": labels["bbbox.install"],
            "bbbox.home": "true"}}]))
    elif args[:2] == ["image", "tag"]:
        _, _, image, tag = args
        assert image in tags.values() or any(c.get("Image") == image for c in containers.values())
        tags[tag] = image
        state["actions"].append(args)
    elif args[:2] == ["ps", "-a"]:
        print("\n".join(name for name in containers if name != WORKER))
    elif args[:2] == ["ps", "-aq"]:
        print((WORKER if WORKER in containers else "") if "--filter" in args else "\n".join(containers))
    elif args[:2] == ["network", "ls"]:
        print("bb_default" if state["network"] else "")
    elif args[:3] == ["network", "inspect", "bb_default"]:
        print(json.dumps([{"Id": state["network"], "Driver": "bridge",
                           "IPAM": {"Config": [{"Subnet": "172.20.0.0/16"}]}}]))
    elif args[0] == "inspect":
        print(json.dumps([containers[args[1]]]))
    elif args == ["exec", "bb", "bb", "--version"]:
        print(state.get("version", TARGET))
    elif args == ["exec", "bb", "bb", "plugin", "list", "--json"]:
        print(json.dumps({"plugins": state["plugins"]}))
    elif args == ["exec", "bb", "bb", "plugin", "install", BROWSER["source"], "--yes"]:
        assert not any(row["id"] == BROWSER["id"] for row in state["plugins"])
        state["plugins"].append(BROWSER)
        state["actions"].append(args)
    elif args == ["exec", "bb", "bb", "plugin", "enable", BROWSER["id"]]:
        browser, = (row for row in state["plugins"] if row["id"] == BROWSER["id"])
        browser.update(BROWSER)
        state["actions"].append(args)
    elif args[:5] == ["exec", "bb", "bb", "thread", "list"]:
        print(json.dumps(state["threads"].get(args[args.index("--offset") + 1], [])))
    elif args == ["exec", "-u", "box", WORKER, "cat", WORKER_HOSTS]:
        gh = state.get("gh", {})
        hosts = gh.get("hosts", "github.com:\n    oauth_token: " + gh.get("token", "") + "\n")
        if hosts is None:  # the file is missing
            sys.exit(1)
        sys.stdout.write(hosts)
    elif args[:6] == ["exec", "-u", "node", "bb", "sh", "-c"] and args[-1] == CONTROLLER_HOSTS:
        if state.get("controller_read_fails"):
            sys.stderr.write("Error response from daemon: container is restarting\n")
            sys.exit(1)
        if state.get("controller_hosts") is None:
            print("absent")
        else:
            print(sha256(bytes.fromhex(state["controller_hosts"])).hexdigest(), CONTROLLER_HOSTS)
    elif args == ["exec", "-i", "-u", "node", "bb", "/usr/local/bin/write-gh-hosts"]:
        data = sys.stdin.buffer.read()
        if state.get("controller_write_fails"):
            sys.exit(1)
        state["controller_hosts"] = data.hex()
    elif args == ["exec", "-u", "node", "bb", "rm", "-f", CONTROLLER_HOSTS]:
        state["controller_hosts"] = None
    elif args == ["exec", "bb", "bb", "plugin", "reload", "github"]:
        if state.get("reload_fails"):
            sys.exit(1)
        state.setdefault("reloads", []).append("github")
    elif args[:4] == ["exec", "-i", "-u", "node"]:
        print("null")
    elif args[:6] == ["exec", "bb", "bb", "box", "machines", "--json"]:
        rows = [] if WORKER not in containers else [{
            "id": "fixture", "name": "dev-box", "kind": "linux", "provider": "Docker",
            "state": "ready", "enrol": {"hostId": "host-fixture", "state": "enrolled"},
            "sizeNow": {"cores": 2, "memoryGiB": 3}}]
        print(json.dumps(rows))
    elif args[:6] == ["exec", "bb", "bb", "machine", "list", "--json"]:
        print(json.dumps([{"id": "host-fixture", "name": "dev-box",
                           "machineProviderId": "bb-box", "status": "connected"}]))
    elif args[:6] == ["exec", "bb", "bb", "box", "stop", "fixture"]:
        assert containers["bb"]["State"]["Running"]
        if WORKER in containers:
            containers[WORKER]["State"].update(Running=False, Status="exited")
    elif args[:6] == ["exec", "bb", "bb", "box", "start", "fixture"]:
        assert containers["bb"]["State"]["Running"]
        if WORKER in containers:
            containers[WORKER]["State"].update(Running=True, Status="running")
    elif args[:5] == ["exec", "bb", "bb", "access", "require-sign-in"]:
        print('{"requireSignIn":true}')
    elif args == ["exec", "bb", "cat", "/etc/bb-box/source.json"]:
        print(json.dumps(PIN))
    elif args[:6] == ["exec", "-u", "node", "bb", "sh", "-ec"]:
        pass
    elif args[:3] == ["exec", "bb", "cat"]:
        print(containers["bb"]["seccomp"])
    elif args == ["exec", "bb", "sha256sum", "/etc/bb-box/recover.sh"]:
        print(sha256(containers["bb"]["recovery"].encode()).hexdigest())
    elif args == ["exec", "bb-security", "cat", "/policy"]:
        print(containers["bb-security"]["policy"])
    elif args[:3] == ["exec", "bb-security", "/entrypoint.sh"]:
        assert containers["bb-security"]["State"]["Running"]
    elif args[:3] == ["exec", "bb", "curl"]:
        assert containers["bb"]["State"]["Running"]
    elif args[:5] == ["exec", "-u", "box", WORKER, "gh"]:
        assert args[5:] == ["auth", "token", "--hostname", "github.com"], args
        gh = state.get("gh", {"signed_out": True})
        if gh.get("fail"):
            sys.exit(125)
        if gh.get("signed_out"):
            sys.stderr.write("no oauth token found for github.com\n")
            sys.exit(1)
        print(gh["token"])
    elif args[:5] == ["exec", "-u", "box", WORKER, "curl"]:
        assert containers[WORKER]["State"]["Running"]
    else:
        raise AssertionError(args)
    state_file.write_text(json.dumps(state))


if __name__ == "__main__":
    fake_command(sys.argv[1], sys.argv[2:])
