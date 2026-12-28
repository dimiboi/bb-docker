"""Reduced model of f5d4d56's retained Box reconciler for standalone offline tests."""

import json
import subprocess


REPO = "https://github.com/dimiboi/bb-box.git"
PIN = "35585411761f25219d5031abb72f880705bbaea2"
SOURCE = f"git:{REPO}@{PIN}"


def docker(*args):
    result = subprocess.run(("docker", *args), capture_output=True, text=True)
    result.check_returncode()
    return result.stdout


def bb(*args):
    return json.loads(docker("exec", "bb", "bb", *args, "--json"))


def check_plugin():
    plugin, = [row for row in bb("plugin", "list")["plugins"] if row["id"] == "bb-box"]
    source = bb("plugin", "source", "bb-box")
    if source["requested"] != SOURCE or source["resolved"] != f"{REPO}@{PIN} ({PIN[:12]})":
        raise RuntimeError("Existing BB Box plugin differs from the pin")
    return plugin["status"]


def converge(src, tag, image_id, worker, box_id, machine_id, *, apply, reserve=None,
             status=False, recovering=False, expected_seccomp=None, actions_out=None):
    # The older release checks the exact destination and agreement of its Docker
    # labels. It neither checks overlapping mounts nor asks BB for its install ID.
    check_plugin()
    item, = json.loads(docker("inspect", worker))
    home, = [mount for mount in item["Mounts"] if mount["Destination"] == "/home/box"]
    assert home["Name"] == f"bbbox-{box_id}-home" and home["Type"] == "volume" and home["RW"]
    volume, = json.loads(docker("volume", "inspect", home["Name"]))
    labels = item["Config"]["Labels"]
    assert volume["Labels"]["bbbox.install"] == labels["bbbox.install"]
    assert volume["Labels"]["bbbox.box"] == labels["bbbox.box"] == box_id
    machine, = [entry for entry in bb("box", "machines") if entry["id"] == box_id]
    assert machine["enrol"]["hostId"] == machine_id
    stopped = not item["State"]["Running"]
    if apply:
        if item["Image"] != image_id:
            bb("box", "machines", "rebuild", box_id)
            worker, = docker("ps", "-aq", "--no-trunc", "--filter", f"label=bbbox.box={box_id}").splitlines()
        if stopped:
            assert recovering
            bb("box", "start", box_id, "--machine")
    return worker, box_id, machine_id
