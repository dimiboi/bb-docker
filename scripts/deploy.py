"""Send one committed release to the configured Docker host over SSH."""

import argparse
import base64
import io
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import zipfile


def target(path):
    settings = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or key not in ("DEPLOY_HOST", "DEPLOY_ROOT") or key in settings:
                raise SystemExit("Invalid .deploy.env. See .deploy.env.example")
            settings[key] = value.strip()
    host = os.environ.get("DEPLOY_HOST", settings.get("DEPLOY_HOST", ""))
    root = os.environ.get("DEPLOY_ROOT", settings.get("DEPLOY_ROOT", ""))
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_@.-]*", host):
        raise SystemExit("Set DEPLOY_HOST to an SSH alias or user@hostname in .deploy.env")
    if (not re.fullmatch(r"/[a-zA-Z0-9_./-]+", root)
            or PurePosixPath(root).parent == PurePosixPath(root)
            or ".." in PurePosixPath(root).parts or root.startswith("//")):
        raise SystemExit("Set DEPLOY_ROOT to a private absolute directory in .deploy.env")
    return host, root


def git(*args):
    return subprocess.check_output(["git", *args])


def release(revision):
    private = ("data", "engine/issuer", "engine/server", "config/bb.env",
               "config/engine.env", ".deploy.env", ".env", "engine/.env")
    if git("ls-tree", "-r", "--name-only", revision, "--", *private):
        raise SystemExit("Private deployment files are tracked. Refusing to send this revision.")
    return git("archive", "--format=tar", revision)


def payload(action, root, revision):
    # Send importable modules from the same commit as the release. Compress
    # the application to stay below Linux's 128 KiB per-argument limit.
    app = io.BytesIO()
    with zipfile.ZipFile(app, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        bundle.writestr("__main__.py", git("show", revision + ":scripts/host.py"))
        for package in ("scripts", "worker"):
            bundle.writestr(package + "/__init__.py", b"")
        for module in ("scripts/continuity.py", "scripts/sample.py", "scripts/lifecycle.py", "scripts/box.py",
                       "scripts/box_pin.py", "scripts/controller.py", "scripts/github_login.py", "worker/codex_guard.py"):
            bundle.writestr(module, git("show", revision + ":" + module))
    encoded = base64.b64encode(app.getvalue()).decode()
    launcher = git("show", revision + ":scripts/ssh.py").decode()
    command = shlex.join(["python3", "-I", "-c", launcher, encoded, action, root, revision])
    return command, release(revision) if action in ("plan", "deploy") else b""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "deploy", "status", "recover"))
    action = parser.parse_args().action
    os.chdir(Path(__file__).resolve().parents[1])
    host, root = target(Path(".deploy.env"))
    if action in ("plan", "deploy") and git("status", "--porcelain", "--untracked-files=all"):
        raise SystemExit("Commit or set aside local changes first. Only committed files are deployed.")

    revision = git("rev-parse", "--verify", "HEAD").decode().strip()
    command, archive = payload(action, root, revision)
    print(f"{action} on {host} in {root} (client revision {revision[:12]})", flush=True)
    return subprocess.run(
        ["ssh", "-T", "-a", "-o", "BatchMode=yes", host, command], input=archive
    ).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
