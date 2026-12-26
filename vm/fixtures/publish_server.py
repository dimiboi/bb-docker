"""Loopback-only Git smart HTTP, GitHub API and Claude model fixtures."""
import base64
import hashlib
from http.client import parse_headers
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import threading
from urllib.parse import unquote, urlsplit

if __package__:
    from .claude_responder import encode_events, tool_output
    from .publish_probe import push, run, REPO
else:
    sys.path.insert(0, str(Path(__file__).parent))
    from claude_responder import encode_events, tool_output
    from publish_probe import push, run, REPO


TOOL_ID = "toolu_publish"
EXPECTED = "rejected-git-authentication-failed"


class FixtureServer(HTTPServer):
    failed = False

    def handle_error(self, request, client_address):
        # Handler exceptions may contain credentials. Report failure in check().
        self.failed = True


class Silent(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.server.failed = True
        self.send(code)

    def read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or self.headers.get("Transfer-Encoding") is not None:
            raise ValueError("Invalid fixture request framing")
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("Incomplete fixture request body")
        return body

    def contains_token(self, body):
        token = self.server.token
        return (token in self.requestline or token in unquote(self.path)
                or token in str(self.headers) or token.encode() in body)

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
        host = self.headers["Host"].split(":")[0].lower()
        auth = self.headers.get("Authorization", "")
        probe = self.headers.get("X-Probe", "")
        body = self.read_body()
        if host == "other.test":
            if "Authorization" in self.headers or self.contains_token(body):
                return self.send_error(400)
            self.server.other.append((self.path, probe))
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
            return self.send(404)
        if host == "github.com" and self.path == "/literal":
            self.server.literal.append(probe)
            return self.send(200)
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
        response = BytesIO(raw)
        headers = parse_headers(response)
        status = int(headers.get("Status", "200").split()[0])
        del headers["Status"], headers["Content-Length"]
        self.send(status, response.read(), headers.items())


class Model(Silent):
    def do_POST(self):
        raw = self.read_body()
        if self.contains_token(raw):
            return self.send_error(400)
        body = json.loads(raw)
        if self.server.token in json.dumps(body):
            return self.send_error(400)
        outcome = tool_output(body["messages"], TOOL_ID)
        if outcome is None:
            if self.server.calls:
                return self.send_error(400)
            self.server.calls += 1
            payload = encode_events(body["model"], tool_id=TOOL_ID,
                                    command="python3 -I /opt/publish_probe.py")
        else:
            if self.server.calls != 1 or self.server.result is not None or outcome != EXPECTED:
                return self.send_error(400)
            self.server.result = outcome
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


def verify_transport(mode, github):
    assert mode in {"api-only", "candidate"}
    assert [target for target, _ in github.other] == ["/direct", "/redirected"]
    placeholder = github.other[0][1]
    assert placeholder and github.other[1][1] == placeholder and github.token not in placeholder
    expected_literal = github.token if mode == "candidate" else placeholder
    assert github.literal == [expected_literal], "Unexpected literal header substitution"
    assert github.attempts == [("fixture", placeholder)], "Re-evaluate Git Basic substitution support"


def check(mode, github, model):
    root = Path.home() / "github-fixture"
    root.mkdir()
    github.root = root
    github.repo = root / (REPO + ".git")
    github.token = secrets.token_hex(24)
    github.attempts, github.other, github.literal = [], [], []
    github.user = github.redirect = github.invalid_auth = False
    model.token = github.token
    model.calls, model.result = 0, None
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
    push("probe-control", sha)
    assert github.attempts and not github.failed, "Authenticated Git control failed"
    github.attempts.clear()
    print(mode, "HTTPS Git push and remote SHA control passed")

    env = dict(os.environ, ANTHROPIC_BASE_URL=f"http://127.0.0.1:{model.server_port}",
               ANTHROPIC_API_KEY="synthetic", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    # Use the image launcher. Claude sets the sandbox client trust bundle.
    env.pop("GIT_SSL_CAINFO")
    env.pop("SSL_CERT_FILE")
    result = subprocess.run(["/usr/local/bin/claude-bb", "--bare", "--settings", "{}",
                             "--no-session-persistence", "--tools", "Bash", "--allowedTools", "Bash",
                             "--max-turns", "2", "-p", "Run the local publication probe"],
                            env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=100)
    assert github.token.encode() not in result.stdout + result.stderr, "Credential in Claude output"
    progress = Path("progress").read_text() if Path("progress").exists() else "missing"
    assert progress in {"start", "helper", "api", "direct", "redirect", "literal", "git", "missing"}
    print(mode, "stage", progress, "API", github.user,
          "invalid auth", github.invalid_auth, "redirect", github.redirect,
          "other-host requests", len(github.other), "literal requests", len(github.literal),
          "Basic attempts", len(github.attempts))
    assert not github.failed and github.user and github.redirect and not github.invalid_auth
    verify_transport(mode, github)
    assert not model.failed and model.result == EXPECTED, "Expected exactly one Git authentication failure"
    assert progress == "git" and result.returncode == 0 and model.calls == 1 and b"fixture-finished" in result.stdout
    assert not run("git", "-C", str(github.repo), "branch", "--list", "probe-sandbox")
    print(mode, "API and literal header verified, Git Basic carried only the masked value, no cross-host leak")


if __name__ == "__main__":
    if sys.flags.optimize or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Requires isolation and assertions enabled")
    assert all(socket.gethostbyname(host) == "127.0.0.1" for host in ("github.com", "api.github.com", "other.test"))
    assert Path("/etc/bb-sandbox-canary").read_text().strip() == "synthetic"
    assert os.getuid() != 0
    os.umask(0o077)
    with FixtureServer(("127.0.0.1", 443), Github) as service, FixtureServer(("127.0.0.1", 0), Model) as responder:
        check(sys.argv[1], service, responder)
