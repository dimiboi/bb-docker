"""Select deployment suites from a PR merge diff or the complete push range."""
import json
import os
import subprocess


def suites(base):
    # Manual dispatch, initial pushes and unavailable force-push bases run both.
    if base:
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
    print("suites=" + json.dumps(suites(os.environ.get("BASE"))))
