"""Observe BB through its CLI and retain only private references and digests."""
from importlib.resources import files
import json
import subprocess

from scripts.lifecycle import digest


def check(value):
    if not value:
        raise ValueError()


def observe(docker, worker=None, endpoint=None, *, offline=False, before=None):
    def bb(*args):
        return json.loads(docker("exec", "bb", "bb", *args, "--json"))

    def probe(kind, user, container):
        expected = (before or {}).get(kind)
        path = expected["path"] if expected else None
        data = docker("exec", "-i", "-u", user, container, "/usr/bin/python3", "-I", "-",
                      kind, endpoint or "-", json.dumps(path),
                      input_bytes=files("scripts").joinpath("sample.py").read_bytes())
        actual = json.loads(data)
        check(not expected or actual == expected)
        return actual

    result = dict(offline=offline, worker=bool(worker))
    stage = "listing"
    try:
        if not offline:
            threads, hosts, events = {}, {}, {}
            offset = 0
            while True:
                rows = bb("thread", "list", "--include-hidden", "--include-archived",
                          "--limit", "200", "--offset", str(offset))
                check(isinstance(rows, list) and len(rows) <= 200)
                for row in rows:
                    stage = "association"
                    ident = row["id"]
                    check(ident and ident not in threads)
                    view = bb("thread", "show", ident)
                    detail = view["thread"]
                    keys = ("id", "projectId", "environmentId", "visibility", "archivedAt")
                    check(all(detail[k] == row[k] for k in keys))
                    env = row["environmentId"]
                    primary = view["environment"]
                    check((env is None and primary is None) or
                          (env and primary["id"] == env))
                    attached = detail.get("workEnvironmentIds", [])
                    check(isinstance(attached, list))
                    if "workEnvironments" in view:
                        check(sorted(attached) == sorted(item["id"] for item in view["workEnvironments"]))
                    for key in ([env] if env else []) + attached:
                        check(key)
                        if key not in hosts:
                            item = bb("environment", "show", key)
                            check(item["id"] == key)
                            hosts[key] = item["hostId"]
                    if primary is not None:
                        check(hosts[env] == primary["hostId"])
                    threads[ident] = digest([[row[k] for k in keys], hosts.get(env),
                                             {key: hosts[key] for key in attached},
                                             {k: detail[k] for k in ("hostId",) if k in detail}])
                    category = "archived" if row["archivedAt"] is not None else row["visibility"]
                    check(category in ("visible", "hidden", "archived"))
                    original = (before or {}).get("events", {}).get(category)
                    if category not in events and (not original or original["thread"] == ident):
                        stage = "history"
                        history = bb("thread", "log", ident, "--limit", "1")
                        check(isinstance(history, list) and len(history) <= 1)
                        if history:
                            event = history[0]
                            check(event["threadId"] == ident and event["id"] and event["type"])
                            events[category] = dict(thread=ident, event=digest(event))
                stage = "listing"
                offset += len(rows)
                if len(rows) < 200:
                    break
            result.update(threads=threads, events=events)
            for stage, actual in (("threads", threads), ("events", events)):
                check(all(actual.get(k) == v for k, v in (before or {}).get(stage, {}).items()))
            stage = "upload"
            result[stage] = probe(stage, "node", "bb")
        if worker:
            stage = "worker storage"
            result["storage"] = probe("storage", "box", worker)
        elif before:
            check(not before.get("worker"))
        return result
    except (RuntimeError, OSError, subprocess.SubprocessError, KeyError, IndexError, ValueError, TypeError):
        raise SystemExit(f"Thread continuity check failed ({stage}). Check access privately.") from None
