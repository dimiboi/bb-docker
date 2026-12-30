"""Check the live bundled BB Box and controller against the verified VM release."""
import json
from pathlib import Path
import sys


def verify():
    src = Path("/srv/bb/current").resolve()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(src))
    from scripts import box, host

    record = host._release_metadata(src.parent, src.name)
    pin = host._release_pin(src, record)
    item = host.inspect("bb")
    host.require(item["Image"] == record["images"]["bb"], "VM controller image differs from current")
    host.check_box_mounts("bb", (m["Destination"] for m in item["Mounts"]
                                if m["Type"] != "tmpfs" or not m["RW"] or m["Destination"] != "/opt/bb-box/dist"),
                          item["HostConfig"].get("Tmpfs") or {})
    host.check_box_image(pin)
    host.require(box.check_plugin(pin) == "running", "VM bundled BB Box did not start")
    worker = record.get("worker")
    if worker:
        host.check_worker_pin(worker["image"], pin)
    print(f"Verified BB Box {pin['version']} ({pin['commit']}) and ephemeral dist", flush=True)


if __name__ == "__main__":
    verify()
