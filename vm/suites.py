"""Test every PR in both guests. Only main pushes use path selection."""
import json
import os
import subprocess


def suites(event, base):
    # Missing and unavailable push bases also run both suites.
    if event == "push" and base:
        result = subprocess.run([
            "git", "diff", "--quiet", "--no-renames", base, "--",
            "worker", "security", "engine", "controller", "config", "scripts", "vm",
            "Dockerfile", ".dockerignore", "docker-compose.yaml", "entrypoint.sh",
            ".deploy.env.example", "justfile", ".github/workflows/e2e.yaml",
        ])
        if result.returncode == 0:
            return ["e2e"]
    return ["e2e", "e2e-full"]


if __name__ == "__main__":
    print("suites=" + json.dumps(suites(os.environ["GITHUB_EVENT_NAME"], os.environ.get("BASE"))))
