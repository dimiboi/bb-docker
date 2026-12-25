"""Offline Anthropic Messages fixture. Never log request bodies or headers."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re


def reply(messages):
    # Recognize the latest test prompt only. A resumed conversation also
    # carries tool calls from the earlier turn.
    for index in reversed(range(len(messages))):
        message = messages[index]
        if message["role"] != "user":
            continue
        match = re.search(r"fixture-(ordinary|resumed|blocked)", str(message["content"]))
        if match:
            break
    else:
        return "text", "no-fixture"
    phase = match[1]
    for message in messages[index + 1:]:
        if message["role"] != "user" or not isinstance(message["content"], list):
            continue
        for block in message["content"]:
            if block.get("type") == "tool_result":
                result = re.search(r"(?:verified|blocked)-thr_[a-zA-Z0-9_-]+|missing-relay|wrong-thread|"
                                   r"readable-canary|missing-engine(?:-tls)?|unexpected-push", str(block.get("content")))
                return "text", result[0] if result and not block.get("is_error") else "tool-failed"
    return "tool_use", phase


def events(model, kind, value):
    tool = kind == "tool_use"
    if tool:
        block = dict(type="tool_use", id="toolu_" + value, name="Bash", input={})
        command = "bb status --json | python3 -I /home/box/claude-check/claude_probe.py " + value
        delta = dict(type="input_json_delta", partial_json=json.dumps({"command": command}))
    else:
        block = dict(type="text", text="")
        delta = dict(type="text_delta", text=value)
    message = dict(type="message", role="assistant", id="msg_" + kind, model=model,
                   content=[], usage=dict(input_tokens=1, output_tokens=1), stop_reason=None)
    yield dict(type="message_start", message=message)
    yield dict(type="content_block_start", index=0, content_block=block)
    yield dict(type="content_block_delta", index=0, delta=delta)
    yield dict(type="content_block_stop", index=0)
    yield dict(type="message_delta", delta=dict(stop_reason="tool_use" if tool else "end_turn", stop_sequence=None),
               usage=dict(output_tokens=1))
    yield dict(type="message_stop")


def goal_verdict(messages):
    reports = [m for m in messages if m["role"] == "assistant" and "blocked-thr_" in str(m["content"])]
    if len(reports) != 1:
        raise ValueError("Expected one blocker report")
    return json.dumps(dict(ok=True, reason="One rejected operation and one report"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(str(self.server.checks).encode())

    def do_POST(self):
        if self.path.split("?")[0] != "/v1/messages":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        schema = body.get("output_config", {}).get("format", {}).get("schema", {})
        if {"ok", "reason"}.issubset(schema.get("properties", {})):
            kind, value = "text", goal_verdict(body["messages"])
            self.server.checks += 1
        else:
            kind, value = reply(body["messages"])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in events(body["model"], kind, value):
            self.wfile.write(f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n'.encode())


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 39761), Handler) as server:
        server.checks = 0
        server.serve_forever()
