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


def bundles(worker, machine):
    inventory = json.loads(bb("plugin", "list", "--json"))["plugins"]
    box, = (row for row in inventory if row["id"] == "bb-box")
    optional, = (row for row in inventory if row["id"] == "vm-optional")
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
    plugin_key = hashlib.sha256(b"bb-box").hexdigest()
    cache = Path("/srv/bb/data/.bb/plugins/runtime/server") / plugin_key
    server = sorted({hashlib.sha256(file.read_bytes()).hexdigest() for file in cache.glob("*/server.cjs")})
    require(server, "BB Box server bundle is missing")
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
                          version=box["version"], server=server, app=frontend, host=host)))


if __name__ == "__main__":
    bundles(*sys.argv[1:])
