"""Observe effective BB Box bundles and the user plugin in a disposable guest."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time


def docker(*args, data=None):
    return subprocess.check_output(["docker", *args], input=data, timeout=60)


def bb(*args):
    return docker("exec", "bb", "bb", *args)


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check_server(version):
    method = "variables.state"
    # This RPC is callable but unpublished in BB's discovery API.
    result = subprocess.run(["docker", "exec", "bb", "bb", "plugin", "rpc", "call", "bb-box", method, "--json"],
                            capture_output=True, timeout=60)
    if version == "0.6.1":
        diagnostic = result.stderr + result.stdout
        require(result.returncode == 1 and all(part in diagnostic for part in (
            b"unknown_method", b"has no rpc method", method.encode())),
            "Running BB Box 0.6.1 did not reject variables.state as an unknown method")
        return
    require(version == "0.7.1" and result.returncode == 0,
            "Running BB Box 0.7.1 did not execute variables.state")
    state = json.loads(result.stdout)
    require(isinstance(state, dict) and isinstance(state.get("systemNames"), list)
            and isinstance(state.get("projects"), list),
            "Running BB Box 0.7.1 did not execute variables.state")


def bundles(worker, machine, version):
    inventory = json.loads(bb("plugin", "list", "--json"))["plugins"]
    box, = (row for row in inventory if row["id"] == "bb-box")
    optional, = (row for row in inventory if row["id"] == "vm-optional")
    require(box["status"] == "running" and box["version"] == version, "Unexpected running BB Box version")
    check_server(version)
    require(optional["status"] == "running" and optional["version"] == "1.0.0"
            and bb("vm-optional", "check").strip() == b"optional-plugin-marker",
            "Optional plugin stopped working")
    install = json.loads(bb("box", "install-id", "--json"))["installId"]
    registration = json.loads(bb("plugin", "source", "bb-box", "--json"))["installedAt"]
    optional_registration = json.loads(bb("plugin", "source", "vm-optional", "--json"))["installedAt"]
    bundle = box["app"]["bundle"]
    frontend = docker("exec", "-i", "bb", "node", "-", bundle["jsUrl"],
                      data=Path(__file__).with_name("app_asset.cjs").read_bytes()).decode()
    require(bundle["compatible"] and frontend == hashlib.sha256(
        docker("exec", "bb", "cat", "/opt/bb-box/dist/app.js")).hexdigest(),
        "Served BB Box frontend does not match the generated bundle")
    host = hashlib.sha256(docker("exec", "bb", "cat", "/opt/bb-box/dist/host.js")).hexdigest()
    docker("exec", "-i", "bb", "sh", "-ec", "cat >/tmp/vm-monitor-input.json",
           data=json.dumps(dict(machineId=machine, force=True)).encode())
    result = json.loads(bb("plugin", "rpc", "call", "bb-box", "monitor.machine", "--input-file",
                           "/tmp/vm-monitor-input.json", "--json"))
    require("cpu" in result and "runtime" in result, "BB Box monitor did not exercise the host plugin")
    artifact = f"/home/box/.bb-machines/bb.local-38886/plugin-host-artifacts/bb-box/{host}/host.mjs"
    for attempt in range(30):
        found = subprocess.run(["docker", "exec", "-u", "box", worker, "cat", artifact], capture_output=True)
        if found.returncode == 0:
            require(hashlib.sha256(found.stdout).hexdigest() == host, "Worker host artifact differs from controller")
            break
        if attempt == 29:
            raise SystemExit("Worker did not download the current BB Box host artifact")
        time.sleep(2)
    print(json.dumps(dict(install=install, registration=registration, optional=optional_registration,
                          app=frontend, host=host)))


if __name__ == "__main__":
    bundles(*sys.argv[1:])
