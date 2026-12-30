"""Remove the fresh full-suite fixture inside its marked, engine-free guest."""
import json
from pathlib import Path
import shutil
import subprocess
import sys


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def require(condition):
    if not condition:
        raise SystemExit("Unexpected state in fresh full-suite fixture")


def reset(revision, worker, home):
    root = Path("/srv/bb")
    require(Path("/etc/bb-docker-test").read_text().strip() == "bb-docker-test-v1"
            and Path.cwd() == root and not any((root / "engine").iterdir())
            and not (root / "config/engine.env").exists())
    require((root / "current").readlink() == Path("releases") / revision)
    record = json.loads((root / "releases" / (revision + ".json")).read_text())
    require(set(record["images"]) == {"bb", "bb-security"} and home == "bbbox-" + record["box"] + "-home")
    tags = {"bb-controller-local:0.52.1": record["images"]["bb"],
            "bb-local/security:v1": record["images"]["bb-security"],
            record["worker"]["tag"]: record["worker"]["image"]}
    containers = {"bb": record["images"]["bb"], "bb-security": record["images"]["bb-security"],
                  worker: record["worker"]["image"]}
    if "bb-setup" in docker("ps", "-a", "--format", "{{.Names}}").splitlines():
        containers["bb-setup"] = record["images"]["bb"]
    require({docker("inspect", "--format", "{{.Id}}", name) for name in containers}
            == set(docker("ps", "-aq", "--no-trunc").splitlines()))
    require(docker("volume", "ls", "-q").splitlines() == [home])
    require(all(docker("inspect", "--format", "{{.Image}}", name) == image for name, image in containers.items()))
    require(all(docker("image", "inspect", "--format", "{{.Id}}", tag) == image for tag, image in tags.items()))
    docker("rm", "-f", *containers)
    docker("volume", "rm", home)
    docker("network", "rm", "bb_default")
    docker("image", "rm", "--no-prune", *tags)
    for name in ("data", "releases"):
        shutil.rmtree(root / name)
    for name in ("current", ".pending.json", ".attempt.json", ".scratch.json"):
        (root / name).unlink(missing_ok=True)
    (root / "data").mkdir(mode=0o700)
    print("Isolated the fresh installation and retained the guest build cache", flush=True)


if __name__ == "__main__":
    reset(*sys.argv[1:])
