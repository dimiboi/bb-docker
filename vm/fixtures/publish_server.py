"""Loopback-only Git smart HTTP, GitHub API and Claude model fixtures."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import sys
import threading
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).parent))
from claude_responder import encode_events
from publish_probe import publish, run, REPO, PULLS


class Silent(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, payload=b"", headers=()):
        self.send_response(code)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class Github(Silent):
    def do_GET(self):
        target = urlsplit(self.path)
        host = self.headers["Host"].split(":")[0]
        auth = self.headers.get("Authorization", "")
        probe = self.headers.get("X-Probe", "")
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if host == "other.test":
            self.server.other.append((target.path, probe))
            if auth or self.server.token in str(self.headers) or self.server.token.encode() in body:
                self.server.leaked = True
            return self.send(200)
        if host == "api.github.com":
            if target.path == "/redirect":
                self.server.redirect = probe == self.server.token
                return self.send(302, headers=[("Location", "https://other.test/redirected")])
            if auth not in ("token " + self.server.token, "Bearer " + self.server.token):
                self.server.invalid_auth = True
                return self.send(401)
            if target.path == "/user":
                self.server.user = True
                return self.send(200, b'{"login":"fixture"}')
            if target.path == "/" + PULLS:
                if self.command == "POST":
                    request = json.loads(body)
                    assert request["base"] == "main" and request["head"] == "probe-control"
                    self.server.created += 1
                sha = run("git", "-C", str(self.server.repo), "rev-parse", "refs/heads/probe-control").decode()
                pr = dict(number=1, head=dict(ref="probe-control", sha=sha))
                if self.command == "POST":
                    return self.send(201, json.dumps(pr).encode())
                return self.send(200, json.dumps([pr] if self.server.created else []).encode())
            return self.send(404)
        if host != "github.com" or not target.path.startswith("/" + REPO + ".git/"):
            return self.send(404)
        if "git-receive-pack" in self.path:
            if auth.startswith("Basic "):
                user, _, password = base64.b64decode(auth[6:]).decode().partition(":")
                self.server.attempts.append((user, password))
                if user == "fixture" and password == self.server.token:
                    return self.backend(target, body)
            return self.send(401, headers=[("WWW-Authenticate", 'Basic realm="Git"')])
        self.backend(target, body)

    do_POST = do_GET

    def backend(self, target, body):
        env = dict(os.environ, GIT_PROJECT_ROOT=str(self.server.root), GIT_HTTP_EXPORT_ALL="1",
                   REMOTE_USER="fixture", REQUEST_METHOD=self.command, PATH_INFO=target.path,
                   QUERY_STRING=target.query, CONTENT_TYPE=self.headers.get("Content-Type", ""),
                   CONTENT_LENGTH=str(len(body)))
        raw = subprocess.run(["git", "http-backend"], input=body, capture_output=True,
                             env=env, check=True, timeout=15).stdout
        headers, payload = raw.split(b"\r\n\r\n", 1)
        self.send(200, payload, [line.split(": ", 1) for line in headers.decode().splitlines()])

    def log_error(self, *args):
        pass


class Model(Silent):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = body["messages"]
        results = [b for m in messages if isinstance(m["content"], list)
                   for b in m["content"] if b.get("tool_use_id") == "toolu_publish"]
        if not results:
            self.server.calls += 1
            payload = encode_events(body["model"], tool_id="toolu_publish",
                                    command="python3 -I /opt/publish_probe.py")
        else:
            result = results[0]["content"]
            if isinstance(result, list):
                result = result[0].get("text", "")
            self.server.result = result.strip()
            self.server.error = results[0].get("is_error", False)
            payload = encode_events(body["model"], text="fixture-finished")
        self.send(200, payload, [("Content-Type", "text/event-stream")])


def tls(server, root):
    key, cert = root / "key.pem", root / "cert.pem"
    ca, issuer = root / "ca.pem", root / "issuer.pem"
    run("openssl", "req", "-new", "-x509", "-nodes", "-days", "1", "-newkey", "rsa:2048",
        "-subj", "/CN=VM", "-keyout", str(issuer), "-out", str(ca), "-addext",
        "basicConstraints=critical,CA:TRUE")
    request = run("openssl", "req", "-new", "-nodes", "-newkey", "rsa:2048",
                  "-subj", "/CN=github.com", "-keyout", str(key), "-addext",
                  "subjectAltName=DNS:github.com,DNS:api.github.com,DNS:other.test")
    run("openssl", "x509", "-req", "-days", "1", "-CA", str(ca), "-CAkey", str(issuer),
        "-copy_extensions", "copy", "-out", str(cert), data=request + b"\n")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return str(ca)


def check(mode, github, model):
    root = Path.home() / "github-fixture"
    root.mkdir()
    github.root = root
    github.repo = root / (REPO + ".git")
    github.token = secrets.token_hex(24)
    github.created, github.attempts, github.other = 0, [], []
    github.user = github.redirect = github.leaked = github.invalid_auth = False
    model.calls, model.result, model.error = 0, "", True
    cert = tls(github, root)
    for server in (github, model):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ.update(GIT_SSL_CAINFO=cert, SSL_CERT_FILE=cert, NODE_EXTRA_CA_CERTS=cert,
                      GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1")
    hosts = Path.home() / ".config/gh/hosts.yml"
    hosts.parent.mkdir(parents=True, exist_ok=True)
    with hosts.open("x") as stream:
        stream.write("github.com:\n    git_protocol: https\n    user: fixture\n    oauth_token: "
                     + github.token + "\n    users:\n        fixture:\n            oauth_token: " + github.token + "\n")
    run("git", "init", "-q", "--bare", str(github.repo))
    work = root / "checkout"
    run("git", "init", "-q", str(work))
    os.chdir(work)
    run("git", "-c", "user.name=VM", "-c", "user.email=vm@example.test", "commit", "-qm", "test", "--allow-empty")
    sha = run("git", "rev-parse", "HEAD").decode()
    Path("fingerprint").write_text(hashlib.sha256(github.token.encode()).hexdigest())

    # Confirm the synthetic server, helper, permissions and exact Git object
    # independently of the provider. This container has no external route.
    for _ in range(2):
        assert publish("probe-control", sha, None, (REPO, "probe-control", sha)) == 1
    assert github.created == 1 and github.attempts
    github.attempts.clear()
    print(mode, "HTTPS Git push, remote SHA and single PR control passed")

    env = dict(os.environ, ANTHROPIC_BASE_URL=f"http://127.0.0.1:{model.server_port}",
               ANTHROPIC_API_KEY="synthetic", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    # Use the image launcher. Claude sets the sandbox client trust bundle.
    env.pop("GIT_SSL_CAINFO")
    env.pop("SSL_CERT_FILE")
    result = subprocess.run(["/usr/local/bin/claude-bb", "--bare", "--settings", "{}",
                             "--no-session-persistence", "--tools", "Bash", "--allowedTools", "Bash",
                             "--max-turns", "2", "-p", "Run the local publication probe"],
                            env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=100)
    assert github.token.encode() not in result.stdout + result.stderr and not github.leaked
    progress = Path("progress").read_text() if Path("progress").exists() else "missing"
    outcome = Path("outcome").read_text() if Path("outcome").exists() else "missing"
    assert progress in {"start", "helper", "api", "direct", "redirect", "git", "missing"}
    assert re.fullmatch("rejected-[a-z0-9-]+|published|missing", outcome)
    print(mode, "stage", progress, "outcome", outcome, "API", github.user,
          "invalid auth", github.invalid_auth, "redirect", github.redirect,
          "other-host requests", len(github.other), "Basic attempts", len(github.attempts))
    if model.error or outcome not in model.result.splitlines():
        print(mode, "Claude status", result.returncode, "calls", model.calls, "error", model.error,
              "signals", [word for word in ("permission", "stopiteration", "oserror", "timeout",
                                           "no such file", "traceback", "sandbox", "not allowed",
                                           "denied", "blocked", "failed") if word in model.result.lower()])
        raise SystemExit("Expected a single successful tool call reporting the probe outcome")
    assert result.returncode == 0 and model.calls == 1 and b"fixture-finished" in result.stdout
    assert github.user and github.redirect and github.created == 1
    assert [path for path, _ in github.other] == ["/direct", "/redirected"]
    placeholder = github.other[0][1]
    assert placeholder and github.other[1][1] == placeholder and placeholder != github.token
    assert progress == "git" and outcome == "rejected-git-authentication-failed"
    assert github.attempts == [("fixture", placeholder)], "Re-evaluate Git Basic substitution support"
    assert not run("git", "-C", str(github.repo), "branch", "--list", "probe-sandbox")
    print(mode, "API substitution verified, Git Basic carried only the masked value, no cross-host leak")


if __name__ == "__main__":
    if sys.flags.optimize or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Requires isolation and assertions enabled")
    assert all(socket.gethostbyname(host) == "127.0.0.1" for host in ("github.com", "api.github.com", "other.test"))
    assert Path("/etc/bb-sandbox-canary").read_text().strip() == "synthetic"
    assert os.getuid() != 0
    os.umask(0o077)
    with ThreadingHTTPServer(("127.0.0.1", 443), Github) as service, ThreadingHTTPServer(("127.0.0.1", 0), Model) as responder:
        check(sys.argv[1], service, responder)
