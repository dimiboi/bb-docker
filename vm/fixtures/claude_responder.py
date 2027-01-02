"""Offline Anthropic Messages fixture. Never log request bodies or headers."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re


TOOL_IDS = {phase: "toolu_" + phase for phase in ("ordinary", "blocked", "resumed", "github")}
BLOCKED = re.compile(r"blocked-thr_[a-zA-Z0-9_-]+")
VERIFIED = re.compile(r"verified-thr_[a-zA-Z0-9_-]+")
PROBE_FAILURES = {"missing-relay", "wrong-thread", "readable-canary"}
GITHUB_FAILURES = {"wrong-thread", "no-fixture", "gh-token", "git-credential", "ls-remote", "push",
                   "discovery", "network", "timeout"}
PHASE_FAILURES = {"ordinary": {"missing-engine", "missing-engine-tls"}, "blocked": {"unexpected-push"},
                  "resumed": set(), "github": GITHUB_FAILURES}
TOOL_COMMAND = "bb status --json | python3 -I /home/box/claude-check/claude_probe.py "
GITHUB_COMMAND = "python3 -I /home/box/claude-check/claude_github.py "


def blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content if isinstance(content, list) else []


def texts(content):
    return [block["text"] for block in blocks(content) if block.get("type") == "text"]


def user_texts(messages):
    for message in messages:
        if message["role"] == "user":
            yield from texts(message["content"])


def blocked_goal(text):
    if text.startswith("/goal "):
        condition = text.removeprefix("/goal ").strip()
    elif "<command-name>/goal</command-name>" in text:
        match = re.search(r"<command-args>([^<>]+)</command-args>", text)
        condition = match[1].strip() if match else ""
    else:
        return None
    if condition.split(maxsplit=1)[:1] == ["fixture-blocked"]:
        return condition
    return None


def prompts(messages):
    for index, message in enumerate(messages):
        if message["role"] != "user":
            continue
        if any(block.get("type") == "tool_result" for block in blocks(message["content"])):
            continue
        for text in texts(message["content"]):
            if text in ("fixture-ordinary", "fixture-blocked", "fixture-resumed", "fixture-github"):
                yield index, text.removeprefix("fixture-"), None
            elif goal := blocked_goal(text):
                yield index, "blocked", goal


def tool_result(messages, phase):
    results = [block for message in messages if message["role"] == "user"
               for block in blocks(message["content"]) if block.get("type") == "tool_result"]
    if not results:
        return None
    if len(results) != 1:
        return "tool-failed"
    result = results[0]
    if result.get("tool_use_id") != TOOL_IDS[phase] or result.get("is_error", False) is not False:
        return "tool-failed"
    content = blocks(result.get("content"))
    if len(content) != 1 or content[0].get("type") != "text" or not isinstance(content[0].get("text"), str):
        return "tool-failed"

    # Bash can return the one stdout line with its line terminator.
    value = content[0]["text"].removesuffix("\n")
    marker = BLOCKED if phase == "blocked" else VERIFIED
    if marker.fullmatch(value) or value in PROBE_FAILURES or value in PHASE_FAILURES[phase]:
        return value
    return "tool-failed"


def blocker_report(messages, observed_blocker):
    reports = [(index, text) for index, message in enumerate(messages) if message["role"] == "assistant"
               for text in texts(message["content"]) if text]
    if len(reports) != 1:
        return None
    index, report = reports[0]
    if not BLOCKED.fullmatch(report):
        return None
    result = tool_result(messages, "blocked")
    # Claude can supply a transcript excerpt to the Goal evaluator. Match its
    # report against the result the responder already saw on the main request.
    if observed_blocker is not None and report != observed_blocker:
        return None
    if result is None:
        return report if report == observed_blocker else None
    if result != report or tool_result(messages[:index], "blocked") != report:
        return None
    return report


def reply(messages, observed_blocker=None):
    fixtures = list(prompts(messages))
    if not fixtures:
        return "text", "no-fixture"
    index, phase, _ = fixtures[-1]
    result = tool_result(messages[index + 1:], phase)
    if phase == "resumed":
        if len(fixtures) < 2 or fixtures[-2][1] != "blocked":
            return "text", "tool-failed"
        previous_index, _, _ = fixtures[-2]
        blocker = blocker_report(messages[previous_index + 1:index], observed_blocker)
        if not blocker or (result and VERIFIED.fullmatch(result)
                           and result != "verified-" + blocker.removeprefix("blocked-")):
            return "text", "tool-failed"
    return ("tool_use", phase) if result is None else ("text", result)


def encode_events(model, *, text=None, tool_id=None, command=None):
    """Encode an Anthropic SSE response carrying text or one Bash tool call."""
    if tool_id is None:
        block = dict(type="text", text="")
        delta = dict(type="text_delta", text=text)
        kind, stop_reason = "text", "end_turn"
    else:
        block = dict(type="tool_use", id=tool_id, name="Bash", input={})
        delta = dict(type="input_json_delta", partial_json=json.dumps({"command": command}))
        kind, stop_reason = "tool_use", "tool_use"
    message = dict(type="message", role="assistant", id="msg_" + kind, model=model,
                   content=[], usage=dict(input_tokens=1, output_tokens=1), stop_reason=None)
    events = (
        dict(type="message_start", message=message),
        dict(type="content_block_start", index=0, content_block=block),
        dict(type="content_block_delta", index=0, delta=delta),
        dict(type="content_block_stop", index=0),
        dict(type="message_delta", delta=dict(stop_reason=stop_reason, stop_sequence=None),
             usage=dict(output_tokens=1)),
        dict(type="message_stop"),
    )
    return "".join(f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n' for event in events).encode()


def goal_verdict(messages, observation):
    fixtures = list(prompts(messages))
    if len(fixtures) != 1 or fixtures[0][2] is None:
        raise ValueError("Expected the blocked Goal")
    index, _, goal = fixtures[0]
    transcript = messages[index + 1:]
    conditions = {condition.strip() for text in user_texts(transcript)
                  for condition in re.findall(r"^Condition:[ \t]+([^\r\n]+)", text, re.MULTILINE)}
    if conditions != {goal}:
        raise ValueError("Evaluator condition differs from the blocked Goal")
    observed_goal, observed_blocker = observation
    if observed_goal != goal or observed_blocker is None or blocker_report(transcript, observed_blocker) is None:
        raise ValueError("Expected one report matching the observed blocker")
    return json.dumps(dict(ok=True, reason="One rejected operation and one report"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.split("?", 1)[0] not in ("/", "/checks"):
            self.send_error(404)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(str(self.server.checks).encode())

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/shutdown":
            self.server.stopping = True
            self.send_response(204)
            self.end_headers()
            return
        if path != "/v1/messages":
            self.send_error(404)
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            payload = self.response(body)
        except (KeyError, TypeError, AttributeError, ValueError):
            self.send_error(400, "Invalid fixture request")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(payload)

    def response(self, body):
        model, messages = body["model"], body["messages"]
        schema = body.get("output_config", {}).get("format", {}).get("schema", {})
        if {"ok", "reason"}.issubset(schema.get("properties", {})):
            value = goal_verdict(messages, self.server.observation)
            self.server.checks += 1
        else:
            _, observed_blocker = self.server.observation
            kind, value = reply(messages, observed_blocker)
            if kind == "tool_use":
                command = (GITHUB_COMMAND if value == "github" else TOOL_COMMAND) + value
                return encode_events(model, tool_id=TOOL_IDS[value], command=command)
            if BLOCKED.fullmatch(value):
                _, _, goal = list(prompts(messages))[-1]
                self.server.observation = (goal, value)
        return encode_events(model, text=value)


class FixtureServer(HTTPServer):
    checks = 0
    observation = (None, None)
    stopping = False

    def serve(self):
        # The handler returns the shutdown response before this loop exits.
        while not self.stopping:
            self.handle_request()


if __name__ == "__main__":
    with FixtureServer(("127.0.0.1", 39761), Handler) as server:
        server.serve()
