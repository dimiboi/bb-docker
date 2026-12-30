"""Reconcile the deployment-owned settings on the BB controller."""

import json
from pathlib import Path
import re
import select
import subprocess
import tempfile
import time


URL_KEY = "machineServerUrl"
IDLE_KEY = "idleProviderSessionTimeoutMinutes"
IDLE_VALUES = {0, 5, 10, 30, 60}
GLOBAL_KEY = "concurrency"
PLUGIN = "browser-automation"
PLUGIN_SOURCE = "builtin:" + PLUGIN
ENV_KEY = "BB_CLAUDE_CODE_EXECUTABLE"
BEGIN = "<!-- BEGIN bb-docker managed worker instructions -->"
END = "<!-- END bb-docker managed worker instructions -->"
MAX_OUTPUT = 4 * 1024 * 1024
MAX_INSTRUCTIONS = 64 * 1024

# Compose runs bb-server as node with its production data directory at ~/.bb.
# Keep the owner document in the container. Return a fixed change indicator.
AGENTS_SCRIPT = r"""
const fs = require("node:fs");
const path = require("node:path");
const [mode, begin, end, limitArg, dir] = process.argv.slice(1);
const limit = Number(limitArg);
const {O_RDONLY, O_DIRECTORY, O_NOFOLLOW, O_NONBLOCK} = fs.constants;
const decoder = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true});

function read(fd) {
  const buffer = Buffer.alloc(limit + 1);
  let length = 0;
  while (length < buffer.length) {
    const count = fs.readSync(fd, buffer, length, buffer.length - length);
    if (!count) return decoder.decode(buffer.subarray(0, length));
    length += count;
  }
  throw Error("instructions exceed size limit");
}

function readAgents(file) {
  let fd;
  try {
    fd = fs.openSync(file, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
  } catch (error) {
    if (error.code === "ENOENT") return {text: "", stat: null};
    throw error;
  }
  try {
    const stat = fs.fstatSync(fd, {bigint: true});
    if (!stat.isFile() || stat.nlink !== 1n || stat.uid !== BigInt(process.getuid())
        || (stat.mode & 0o7000n)) throw Error("unsafe AGENTS.md");
    return {text: read(fd), stat};
  } finally {
    fs.closeSync(fd);
  }
}

if (process.env.BB_DATA_DIR && process.env.BB_DATA_DIR !== dir)
  throw Error("unexpected data directory");

const dirfd = fs.openSync(dir, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
const anchored = "/proc/self/fd/" + dirfd;
const file = anchored + "/AGENTS.md";
const current = readAgents(file);
const block = begin + "\n" + read(0) + end + "\n";
const lines = current.text.match(/[^\n]*\n|[^\n]+$/g) ?? [];
const markers = lines.flatMap((line, i) =>
  line.includes(begin) || line.includes(end) ? [i] : []);
let next;
if (markers.length === 0) {
  const separator = current.text && !current.text.endsWith("\n") ? "\n" : "";
  next = current.text + separator + block;
} else {
  const [first, last] = markers;
  if (markers.length !== 2 || lines[first].replace(/\r?\n$/, "") !== begin
      || lines[last].replace(/\r?\n$/, "") !== end) {
    throw Error("malformed AGENTS.md markers");
  }
  next = lines.slice(0, first).join("") + block + lines.slice(last + 1).join("");
}
if (Buffer.byteLength(next) > limit) throw Error("AGENTS.md exceeds size limit");
const changed = next !== current.text;
if (changed && mode === "apply") {
  const scratch = fs.mkdtempSync(anchored + "/.bb-docker-agents-");
  const temp = path.join(scratch, "AGENTS.md");
  try {
    const permissions = current.stat ? Number(current.stat.mode & 0o777n) : 0o600;
    const fd = fs.openSync(temp, "wx", 0o600);
    try {
      fs.writeFileSync(fd, next);
      fs.fchmodSync(fd, permissions);
      if (current.stat && fs.fstatSync(fd, {bigint: true}).gid !== current.stat.gid)
        fs.fchownSync(fd, -1, Number(current.stat.gid));
      fs.fsyncSync(fd);
    } finally {
      fs.closeSync(fd);
    }
    const latest = readAgents(file);
    if (latest.text !== current.text || ["ino", "dev", "ctimeNs"].some(
        key => latest.stat?.[key] !== current.stat?.[key]))
      throw Error("AGENTS.md changed during deployment");
    fs.renameSync(temp, file);
    fs.fsyncSync(dirfd);
  } finally {
    fs.rmSync(temp, {force: true});
    fs.rmdirSync(scratch);
  }
}
fs.closeSync(dirfd);
process.stdout.write(changed ? "changed" : "current");
"""


def _exec(label, *args, data=None, timeout=60, user=None, capture=True):
    """Bound captured output and keep CLI diagnostics and live values private."""
    argv = ["docker", "exec"]
    if data is not None:
        argv.append("-i")
    if user:
        argv.extend(("-u", user))
    argv.extend(("bb", *args))
    deadline = time.monotonic() + timeout
    try:
        # Docker forwards stdin from a file, so a child that fails before
        # reading cannot block a pipe write.
        with tempfile.TemporaryFile() as source:
            if data is not None:
                source.write(data)
                source.seek(0)
            with subprocess.Popen(
                argv, stdin=source if data is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as process:
                try:
                    output = bytearray()
                    if capture:
                        while True:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                                raise RuntimeError(f"{label} timed out")
                            chunk = process.stdout.read1(65536)
                            if not chunk:
                                break
                            output.extend(chunk)
                            if len(output) > MAX_OUTPUT:
                                raise RuntimeError(f"{label} output exceeds limit")
                    code = process.wait(timeout=max(0, deadline - time.monotonic()))
                    if code:
                        raise RuntimeError(f"{label} failed (exit {code})")
                    return bytes(output)
                finally:
                    if process.poll() is None:
                        process.kill()
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{label} timed out") from None
    except OSError:
        raise RuntimeError(f"{label} could not run") from None


def _read(label, *args):
    try:
        result = json.loads(_exec(label, "bb", *args, "--json"))
    except (ValueError, RecursionError):
        raise RuntimeError(f"{label} returned invalid JSON") from None
    if not isinstance(result, dict):
        raise RuntimeError(f"{label} returned an unexpected response")
    return result


def _row(result, field, key, name):
    rows = result.get(field)
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not isinstance(row.get(key), str) for row in rows
    ):
        raise RuntimeError(f"Unexpected BB {field} response")
    matches = [row for row in rows if row[key] == name]
    if len(matches) > 1:
        raise RuntimeError(f"Duplicate managed entry in BB {field}")
    return matches[0] if matches else None


def _plugin_action(source):
    for attempt in range(31):
        row = _row(_read("BB plugin list", "plugin", "list"), "plugins", "id", PLUGIN)
        if row is None:
            return "install"
        if row.get("source") != source:
            raise RuntimeError("Browser Automation has an unmanaged source")
        if type(row.get("enabled")) is not bool:
            raise RuntimeError("Unexpected Browser Automation enabled state")
        if not row["enabled"]:
            return "enable"
        if row.get("status") == "running":
            return None
        if row.get("status") != "starting" or attempt == 30:
            break
        time.sleep(2)
    raise RuntimeError("Browser Automation is enabled but not running. Check BB plugin status.")


def _browser_change(source):
    action = _plugin_action(source)
    if action == "install":
        return ("plugin", action, source, "--yes")
    if action == "enable":
        return ("plugin", action, PLUGIN)
    return None


def _apply_browser(source, args):
    _exec("Apply Browser Automation", "bb", *args, timeout=180, capture=False)
    if args[1] == "install" and _plugin_action(source) == "enable":
        _exec("Enable Browser Automation", "bb", "plugin", "enable", PLUGIN, capture=False)


def converge_browser(*, apply=False, status=False):
    """Reconcile the built-in required even without worker management."""
    change = _browser_change(PLUGIN_SOURCE)
    if not change:
        return False
    if status:
        raise RuntimeError(f"Browser Automation drift: {change[1]} required")
    if apply:
        _apply_browser(PLUGIN_SOURCE, change)
        converge_browser(status=True)
    else:
        print(f"Controller changes needed: {change[1]} {PLUGIN}")
    return True


def _env_missing(note):
    env = _row(_read("BB machine env list", "machine", "env", "list"),
               "variables", "name", ENV_KEY)
    if env is None:
        return True
    if env.get("secret") is not True or "value" not in env or env["value"] is not None:
        raise RuntimeError("Unexpected BB machine environment masking")
    if env.get("note") != note:
        raise RuntimeError(f"Existing {ENV_KEY} is masked and has no matching bb-docker note")
    return False


def _inspect_agents(body, *, apply=False):
    mode = "apply" if apply else "check"
    output = _exec("Controller AGENTS.md " + mode, "node", "-e", AGENTS_SCRIPT,
                   mode, BEGIN, END, str(MAX_INSTRUCTIONS), "/home/node/.bb",
                   data=body, user="node")
    if output not in (b"changed", b"current"):
        raise RuntimeError("Unexpected controller AGENTS.md response")
    return output == b"changed"


def _desired(src):
    try:
        with (src / "config/controller.json").open("rb") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError
        config = json.loads(raw)
        # Explicit keys and inputs keep this reconciler scoped to the controller.
        if not isinstance(config, dict) or set(config) != {
                "generalSettings", "plugins", "machineEnvironment", GLOBAL_KEY}:
            raise ValueError
        general = config["generalSettings"]
        if not isinstance(general, dict) or set(general) != {URL_KEY, IDLE_KEY}:
            raise ValueError
        url = general[URL_KEY]
        idle = general[IDLE_KEY]
        plugins = config["plugins"]
        if plugins != {PLUGIN: PLUGIN_SOURCE}:
            raise ValueError
        environment = config["machineEnvironment"]
        if not isinstance(environment, dict) or set(environment) != {ENV_KEY}:
            raise ValueError
        launcher = environment[ENV_KEY]
        concurrency = config[GLOBAL_KEY]
        if not isinstance(concurrency, dict) or set(concurrency) != {"global"}:
            raise ValueError
        global_limit = concurrency["global"]
        if (type(idle) is not int or idle not in IDLE_VALUES
                or type(global_limit) is not int or global_limit < 1
                or not isinstance(url, str)
                or not re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?", url)
                or not isinstance(launcher, str)
                or not re.fullmatch(r"/usr/local/bin/[A-Za-z0-9_-]+", launcher)):
            raise ValueError
        with (src / "config/worker-agents.md").open("rb") as stream:
            body = stream.read(MAX_INSTRUCTIONS + 1)
        content = body.decode("utf-8")
        if (len(body) > MAX_INSTRUCTIONS or not content.strip()
                or BEGIN in content or END in content):
            raise ValueError
    except (OSError, ValueError, RecursionError, KeyError, TypeError):
        raise RuntimeError("Invalid controller release configuration or worker instructions") from None
    return config, body if body.endswith(b"\n") else body + b"\n"


def _concurrency_status():
    result = _read("BB concurrency-limit status", "concurrency-limit", "status")
    global_limit = result.get("globalLimit")
    if global_limit is not None and (type(global_limit) is not int or global_limit < 1):
        raise RuntimeError("Unexpected BB concurrency globalLimit")
    overrides = result.get("hostOverrides")
    if not isinstance(overrides, list):
        raise RuntimeError("Unexpected BB concurrency hostOverrides")
    hosts = result.get("hosts")
    if not isinstance(hosts, list) or any(not isinstance(row, dict) for row in hosts):
        raise RuntimeError("Unexpected BB concurrency hosts")
    limits = {}
    for row in overrides:
        if (not isinstance(row, dict) or not isinstance(row.get("hostId"), str)
                or not row["hostId"] or type(row.get("limit")) is not int):
            raise RuntimeError("Unexpected BB concurrency host override")
        limits[row["hostId"]] = row["limit"]
    effective = {}
    for row in hosts:
        host_id = row.get("id") or row.get("hostId")
        if (not isinstance(host_id, str) or not host_id or type(row.get("automaticLimit")) is not int
                or type(row.get("effectiveLimit")) is not int):
            raise RuntimeError("Unexpected BB concurrency host limits")
        effective[host_id] = row["effectiveLimit"]
        override = row.get("override")
        if override is not None:
            if type(override) is not int or limits.get(host_id, override) != override:
                raise RuntimeError("Unexpected BB concurrency host override value")
            limits[host_id] = override
    return global_limit, limits, effective


def _changes(config, body, machine_id):
    settings = _read("BB settings show", "settings", "show").get("generalSettings")
    if not isinstance(settings, dict) or URL_KEY not in settings:
        raise RuntimeError("Unexpected BB generalSettings response")
    url = config["generalSettings"][URL_KEY]
    idle = config["generalSettings"][IDLE_KEY]
    if settings[URL_KEY] is not None and not isinstance(settings[URL_KEY], str):
        raise RuntimeError("Unexpected BB machineServerUrl type")
    live_idle = settings.get(IDLE_KEY)
    if IDLE_KEY in settings and type(live_idle) is not int:
        raise RuntimeError("Unexpected BB idleProviderSessionTimeoutMinutes type")

    source = config["plugins"][PLUGIN]
    plugin = _browser_change(source)
    value = config["machineEnvironment"][ENV_KEY]
    note = "Managed by bb-docker. Expected value: " + value

    changes = {}
    if settings[URL_KEY] != url:
        changes[URL_KEY] = ("settings", "general", URL_KEY, url)
    if live_idle != idle:
        changes[IDLE_KEY] = ("settings", "general", IDLE_KEY, str(idle))
    if plugin:
        changes[PLUGIN] = plugin
    if _env_missing(note):
        changes[ENV_KEY] = ("machine", "env", "set", ENV_KEY, "--note", note)
    if _inspect_agents(body):
        changes["AGENTS.md"] = ()
    global_limit, limits, effective = _concurrency_status()
    wanted_global = config["concurrency"]["global"]
    if global_limit != wanted_global:
        changes["concurrency-global"] = (
            "concurrency-limit", "global", str(wanted_global))
    # Only the enrolled worker's override belongs to this deployment.
    if machine_id:
        if limits.get(machine_id) != wanted_global:
            changes["concurrency-host:" + machine_id] = (
                "concurrency-limit", "host", machine_id, str(wanted_global))
        elif global_limit == wanted_global and effective.get(machine_id) != wanted_global:
            raise RuntimeError("BB concurrency drift: unexpected effective worker limit")
    return changes


def converge(src, *, apply=False, status=False, machine_id=None, expected_version=None):
    """Return whether owned state differs or was changed. Status asserts convergence."""
    if expected_version is not None and (apply or status):
        raise RuntimeError("Version override is only for read-only upgrade preview")
    expected = expected_version
    if expected is None:
        expected = json.loads((Path(src) / "controller/package.json").read_text())["dependencies"]["bb-app"]
    if _exec("Check BB package version", "bb", "--version").strip() != expected.encode():
        raise RuntimeError(f"Managed deployment requires BB {expected}. Check the controller image.")
    if status:
        print("BB controller", expected)
    config, body = _desired(Path(src))
    changes = _changes(config, body, machine_id)
    pending = ", ".join(changes)
    print(f"BB masks {ENV_KEY}. Controller verification checks the managed row and its note.")
    if status and changes:
        raise RuntimeError(f"Controller drift: {pending}")
    if not changes:
        return False
    if not apply:
        print(f"Controller changes needed: {pending}")
        return True

    for name, args in changes.items():
        if name == "AGENTS.md":
            _inspect_agents(body, apply=True)
        elif name == PLUGIN:
            _apply_browser(config["plugins"][PLUGIN], args)
        else:
            data = None
            if name == ENV_KEY:
                # Plugin installation may take time. Recheck before upserting.
                if not _env_missing(args[-1]):
                    continue
                data = config["machineEnvironment"][ENV_KEY].encode()
            _exec("Apply controller " + name, "bb", *args, data=data, capture=False)
    remaining = _changes(config, body, machine_id)
    if remaining:
        raise RuntimeError(f"Controller verification failed: {', '.join(remaining)}")
    print(f"Controller changed: {pending}")
    return True
