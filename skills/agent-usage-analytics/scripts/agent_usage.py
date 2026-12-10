#!/usr/bin/env python3
"""Offline agent usage reports. Run --help for the supported workflows."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import queue
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

from usage_common import context_observation, dataset, digest, number, safe_name, timestamp
from usage_accounting import build_report, load_rates, merge
from usage_store import Ledger, normalize_import

AGENTS = ("codex", "claude", "copilot", "grok", "agy")


def guarded_path(value: str) -> Path:
    path = Path(value).expanduser()
    if path.name.lower() in {"auth.json", "credentials.json", ".credentials.json", "hosts.yml", "secrets.env", "oauth_creds.json"} or path.name.startswith(".env"):
        raise ValueError("Credential/configuration files are not usage sources")
    return path


def discover(home: Path) -> list[dict]:
    roots = {"codex": Path(os.environ.get("CODEX_HOME", home / ".codex")) if home == Path.home() else home / ".codex",
             "claude": home / ".claude", "copilot": home / ".copilot", "grok": home / ".grok"}
    return [{"agent": agent, "path": str(path), "exists": path.is_dir(), "contract": "observed-local"}
            for agent, path in roots.items()]


def native_snapshot(raw: dict, agent: str, account: str = "local", observed_at: str | None = None) -> dict:
    """Allowlist numeric fields from Claude statusline or Codex app-server exports."""
    if not isinstance(raw, dict):
        raise ValueError("Native snapshot must be an object")
    data = dataset()
    when = timestamp(observed_at) or timestamp(datetime.now(timezone.utc).isoformat())
    source_id = digest("native_snapshot", agent, account)
    data["sources"].append({"id": source_id, "agent": agent, "origin": "native_export", "contract": "documented",
                             "files_seen": 1, "files_parsed": 1, "rows_seen": 1, "malformed_rows": 0})
    def quota(bucket, value, minutes=None):
        used = number(value.get("used_percentage", value.get("usedPercent", value.get("used_percent"))))
        if used is None and number(value.get("remaining_fraction")) is not None:
            used = 100 * (1 - value["remaining_fraction"])
        duration = number(value.get("windowDurationMins", value.get("window_minutes", minutes)))
        reset = timestamp(value.get("resets_at", value.get("resetsAt", value.get("reset_time"))))
        if used is not None and used <= 100:
            data["quotas"].append({"id": digest(agent, account, bucket, when, used, reset), "agent": agent,
                "account": safe_name(account), "bucket": safe_name(bucket), "window_minutes": duration,
                "resets_at": reset, "used_percent": used, "observed_at": when, "source_id": source_id,
                "origin": "native_export", "device": "owning-agent"})
    # A syntactically valid export can still hold a non-object quota container; ignore it rather than crash.
    def mapping(value):
        return value if isinstance(value, dict) else {}
    if agent == "codex":
        limits = mapping(raw.get("rateLimitsByLimitId")) or {"codex": raw.get("rateLimits", raw)}
        for label, bucket in limits.items():
            if isinstance(bucket, dict):
                for key in ("primary", "secondary"):
                    if isinstance(bucket.get(key), dict):
                        quota(str(label) + ":" + key, bucket[key])
    else:
        for key, value in (mapping(raw.get("rate_limits")) or mapping(raw.get("quota"))).items():
            if isinstance(value, dict):
                quota(key, value, {"five_hour": 300, "seven_day": 10080}.get(key))
    cw = raw.get("context_window")
    sid = raw.get("session_id")
    if isinstance(cw, dict) and isinstance(sid, str):
        current = cw.get("current_usage")
        used = None
        if isinstance(current, dict):
            values = [number(current.get(key)) for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
            if all(v is not None for v in values):
                used = sum(values)
        capacity = number(cw.get("context_window_size"))
        data["contexts"].append(context_observation(agent, safe_name(sid), when, {}, used, capacity,
            source_id=source_id, origin="native_export", provider_percent=number(cw.get("used_percentage")),
            retention_status="native snapshot; category breakdown unavailable"))
    return data


def capture_codex(timeout: float = 15) -> dict:
    executable = shutil.which("codex")
    if executable is None:
        raise ValueError("Codex CLI is unavailable; import an owning-agent quota export instead")
    messages: queue.Queue = queue.Queue()
    process = subprocess.Popen([executable, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
    def reader():
        for line in process.stdout:
            try:
                messages.put(json.loads(line))
            except ValueError:
                pass
        messages.put(None)
    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    def send(value):
        process.stdin.write(json.dumps(value) + "\n")
        process.stdin.flush()
    def receive(request_id):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                response = messages.get(timeout=max(.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            if response is None:
                break
            if response.get("id") == request_id:
                if "error" in response:
                    raise ValueError("Codex usage read was unavailable for this authenticated CLI/version")
                return response.get("result", {})
        raise ValueError("Codex usage read timed out; no model turn was requested")
    try:
        send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "agent-usage-analytics", "version": "1.0.0"}}})
        receive(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read"})
        return receive(2)
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        for stream in (process.stdin, process.stdout):
            if stream:
                stream.close()


# Synthetic demo: two agents, six main sessions, one with three subagents, one branch, a week of requests.
DEMO_START = datetime(2026, 11, 2, 8, 30, tzinfo=timezone.utc)
DEMO_SESSIONS = (
    # agent, session ID, title, day, requests, model, first input, growth, extra
    ("claude", "5f1c2a90-7e4b-4c1d-9a51-2b7c0e9d1a01", "Refactor the billing export pipeline", 0, 14, "claude-opus-5-5",
     21000, 9000, {"compact_after": 9}),
    ("claude", "agent-a3f9c21d7e8b4f60", None, 0, 4, "claude-haiku-5-5", 14000, 6000,
     {"parent": 0, "description": "Map the export modules and their callers", "agent_type": "Explore"}),
    ("claude", "agent-b7e2d94c1a6f3e85", None, 0, 6, "claude-sonnet-5-5", 18000, 7000,
     {"parent": 0, "description": "Write regression tests for the CSV totals", "agent_type": "general-purpose"}),
    ("claude", "agent-c4d8e1f7b2a95c03", None, 1, 3, "claude-sonnet-5-5", 16000, 5000,
     {"parent": 0, "description": "Review the migration plan for gaps", "agent_type": "Plan"}),
    ("claude", "8c4e7b21-3d9f-4a6e-b1c2-5e8f0a7d3b02", "Billing export: streaming variant", 2, 6, "claude-opus-5-5",
     64000, 8000, {"ancestor": 0, "copied": 9}),
    ("claude", "b29d6f13-1c8a-4e57-8f30-9a4c2e6d1b03", "Fix the flaky map tile cache test", 4, 7, "claude-sonnet-5-5",
     19000, 6500, {}),
    ("codex", "019a3e5c-7b21-7d40-9e8f-1c2b3a4d5e04", "Add GeoJSON validation to the parcels API", 1, 10, "gpt-6.1-sol",
     26000, 11000, {}),
    ("codex", "019a4f6d-8c32-7e51-af90-2d3c4b5e6f05", "Tune SQL indexes for parcel search", 5, 8, "gpt-6.1-sol",
     30000, 9500, {}),
    ("codex", "019a5071-9d43-7f62-b0a1-3e4d5c6f7a06", "Draft release notes for version 2.4", 6, 4, "gpt-6-luna",
     12000, 4000, {}),
)
DEMO_TOOLS = {"claude": (("Read", 380, 7400), ("Bash", 220, 2600), ("Grep", 160, 1900), ("Edit", 1400, 120)),
              "codex": (("shell", 260, 3100), ("apply_patch", 1800, 90), ("update_plan", 420, 40))}


def demo_data() -> dict:
    """A realistic synthetic usage history for the visual check of both report views; no real data."""
    data = dataset()
    sources = {agent: digest("demo-source", agent) for agent in ("claude", "codex")}
    for agent, files, rows in (("claude", 6, 1840), ("codex", 3, 920)):
        data["sources"].append({"id": sources[agent], "agent": agent, "origin": "synthetic", "device": "demo-laptop",
                                "contract": "synthetic", "files_seen": files, "files_parsed": files, "rows_seen": rows,
                                "malformed_rows": 1 if agent == "claude" else 0})
    data["warnings"].append({"id": digest("demo-warning"), "code": "malformed_or_partial_line",
                             "source_id": sources["claude"], "line": 412})
    ids = [entry[1] for entry in DEMO_SESSIONS]
    for index, (agent, sid, title, day, count, model, first, growth, extra) in enumerate(DEMO_SESSIONS):
        begin = DEMO_START + timedelta(days=day, hours=index % 4, minutes=7 * index)
        parent = ids[extra["parent"]] if "parent" in extra else None
        prompt = first
        last_at = None
        for k in range(count):
            if k == extra.get("compact_after"):
                prompt = int(prompt * 0.38)
            when = begin + timedelta(minutes=6 * k + (k * k) % 5)
            last_at = timestamp(when.isoformat())
            output = 900 + (k * 377 + index * 131) % 2600
            cached = int(prompt * (0.86 if agent == "claude" else 0.78)) if k else 0
            write = (prompt - cached) if agent == "claude" else 0
            data["usage"].append({"id": digest("demo-usage", sid, k), "agent": agent, "session_id": sid,
                "parent_session_id": parent, "model": model, "timestamp": last_at, "input_tokens": prompt,
                "cache_read_tokens": cached, "cache_write_tokens": write if agent == "claude" else 0,
                "cache_write_5m_tokens": write if agent == "claude" else None, "cache_write_1h_tokens": 0 if agent == "claude" else None,
                "output_tokens": output, "reasoning_tokens": output // 4, "request_count": 1, "account": "demo",
                "device": "demo-laptop", "origin": "synthetic", "quality": "reported", "source_id": sources[agent],
                "speed": "standard", "inference_geo": "global", "unit": "request"})
            prompt += growth + (k * 1300) % 4000
        session = {"id": digest("demo-session", sid), "agent": agent, "session_id": sid, "parent_session_id": parent,
                   "start": timestamp(begin.isoformat()), "end": last_at, "device": "demo-laptop", "origin": "synthetic",
                   "compactions": 1 if "compact_after" in extra else 0, "title": title, "title_source": "ai" if title else None,
                   "role": "subagent" if parent else "branch" if "ancestor" in extra else "main",
                   "ancestor_session_id": ids[extra["ancestor"]] if "ancestor" in extra else None,
                   "description": extra.get("description"), "agent_type": extra.get("agent_type"),
                   "subagent_model": model if parent else None, "inherited_requests_excluded": extra.get("copied")}
        data["sessions"].append(session)
        for t, (name, args, result) in enumerate(DEMO_TOOLS[agent]):
            for call in range(2 + (index + t) % 4):
                data["tools"].append({"id": digest("demo-tool", sid, name, call), "agent": agent, "session_id": sid,
                    "timestamp": last_at, "name": name, "kind": "tool", "argument_chars": args + 17 * call,
                    "result_chars": result + 640 * ((index + call) % 5), "source_id": sources[agent], "origin": "synthetic"})
        if index == 0:
            for call, sub in enumerate(ids[1:4]):
                data["tools"].append({"id": digest("demo-agent-call", sub), "agent": agent, "session_id": sid,
                    "timestamp": last_at, "name": "Agent", "kind": "tool", "argument_chars": 900, "result_chars": 3800 + 700 * call,
                    "source_id": sources[agent], "origin": "synthetic"})
        for skill in {0: ("write-adr",), 5: ("legacy-codebase-workflows",), 6: ("write-prd",)}.get(index, ()):
            data["tools"].append({"id": digest("demo-skill", sid, skill), "agent": agent, "session_id": sid,
                "timestamp": last_at, "name": skill, "kind": "skill", "argument_chars": 40, "result_chars": 120,
                "source_id": sources[agent], "origin": "synthetic"})
        if parent is None or index == 2:
            used = prompt - growth
            window = 200000 if agent == "claude" else 400000
            ratio = 3.1 if agent == "claude" else 4.0
            visible = used * 0.86 * ratio
            shares = {"system_prompt": .05, "tool_schemas": .09, "mcp_tools:docs": .03, "skill_catalog": .02,
                      "loaded_skills": .04 if index in (0, 5, 6) else 0, "instructions": .05, "environment": .005,
                      "user_messages": .06, "assistant_messages": .13, "tool_arguments": .07, "tool_results": .33,
                      "subagent_reports": .05 if index == 0 else 0, "harness_reminders": .035, "reasoning": .02}
            total_share = sum(shares.values())
            chars = {name: int(visible * share / total_share) for name, share in shares.items() if share}
            context = context_observation(agent, sid, last_at, chars, used, window, 1 if "compact_after" in extra else 0, model,
                                          source_id=sources[agent], device="demo-laptop", origin="synthetic")
            if agent == "claude":
                context["autocompact_buffer_tokens"] = 33000
            if index == 0:
                context["loaded_skill_sizes"] = [{"name": "write-adr", "characters": chars["loaded_skills"]}]
            context["parent_session_id"] = parent
            data["contexts"].append(context)
    for agent, bucket, minutes, used in (("codex", "codex:secondary", 10080, 38), ("claude", "seven_day", 10080, 24),
                                         ("claude", "five_hour", 300, 52)):
        data["quotas"].append({"id": digest("demo-quota", agent, bucket), "agent": agent, "account": "demo", "bucket": bucket,
            "window_minutes": minutes, "resets_at": "2026-11-12T09:00:00Z", "used_percent": used,
            "observed_at": "2026-11-08T17:00:00Z", "source_id": sources[agent], "origin": "synthetic"})
    return merge(data)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)
    for command in ("discover", "usage", "collect", "session", "import", "snapshot", "capture-codex", "demo"):
        p = sub.add_parser(command)
        p.add_argument("--home", type=Path, default=Path.home(), help="Explicit user data root; Windows paths work natively or through a WSL mount")
        p.add_argument("--source", action="append", default=[], metavar="AGENT=PATH")
        p.add_argument("--device", default="local")
        p.add_argument("--account", default="local", help="User-chosen alias, not an account ID")
        p.add_argument("--store", type=Path, help="Optional analytics ledger; never a provider database")
        p.add_argument("--out", type=Path, help="Report directory; default: user Documents/Agent Analysis/<unique run>")
        p.add_argument("--format", default="html,json", help="Comma list of html, json, md, docx, or all (default html,json). "
                       "report.json is always written with any report, because the agent reads it")
        p.add_argument("--input", type=Path)
        p.add_argument("--agent", choices=AGENTS, help="Owning agent of a snapshot export (snapshot only; default claude). "
                       "To report one agent, pass only its --source AGENT=PATH")
        p.add_argument("--session", dest="session_id")
        p.add_argument("--current", action="store_true")
        p.add_argument("--since", help="Inclusive date/time in --timezone")
        p.add_argument("--until", help="Exclusive date/time in --timezone")
        p.add_argument("--timezone", default="UTC")
        p.add_argument("--compare-since")
        p.add_argument("--compare-until")
        p.add_argument("--rates", type=Path)
        p.add_argument("--task-map", type=Path, help="JSON session ID -> explicit task category")
        p.add_argument("--attribution-map", type=Path, help="JSON agent:session -> confirmed provider/model route")
        p.add_argument("--share", action="store_true", help="Pseudonymize identifiers in reports")
        p.add_argument("--complete-coverage", action="store_true", help="Declare all relevant device/cloud usage captured for experimental quota calibration")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        from usage_render import parse_formats
        formats = parse_formats(args.format)
        if args.command == "discover":
            print(json.dumps(discover(args.home), indent=2))
            return 0
        if args.current:
            args.session_id = args.session_id or os.environ.get("CODEX_THREAD_ID")
            if not args.session_id:
                raise ValueError("Current session identity is unavailable; provide --session and a source")
        if args.agent and args.command != "snapshot":
            # Silently reporting every agent would answer "only Codex" with all agents.
            raise ValueError("--agent applies to snapshot only; select one agent with --source AGENT=PATH")
        if args.command == "session" and not args.session_id:
            raise ValueError("Session inspection requires --session ID or --current")
        if args.input and args.source:
            raise ValueError("Choose a normalized --input export or native --source paths, not both")
        roots: list[dict[str, str]] = []
        if args.command == "demo":
            data = demo_data()
            roots = [{"agent": agent, "path": "synthetic demo data"} for agent in ("claude", "codex")]
        elif args.command == "import" or (args.input and args.command in ("usage", "session", "collect")):
            if not args.input:
                raise ValueError("Import requires --input normalized.json")
            data = normalize_import(json.loads(guarded_path(str(args.input)).read_text(encoding="utf-8-sig")))
            roots = [{"agent": "import", "path": str(args.input)}]
        elif args.command in ("snapshot", "capture-codex"):
            if args.command == "snapshot" and not args.input:
                raise ValueError("Snapshot requires --input owning-agent-export.json")
            raw = capture_codex() if args.command == "capture-codex" else json.loads(guarded_path(str(args.input)).read_text(encoding="utf-8-sig"))
            snapshot_agent = "codex" if args.command == "capture-codex" else args.agent or "claude"
            data = native_snapshot(raw, snapshot_agent, args.account)
            roots = [{"agent": snapshot_agent,
                      "path": "codex app-server" if args.command == "capture-codex" else str(args.input)}]
        else:
            from usage_collectors import collect
            sources = []
            for item in args.source:
                agent, separator, path = item.partition("=")
                if not separator or agent not in AGENTS:
                    raise ValueError("Source must be AGENT=PATH with a supported agent name")
                sources.append((agent, guarded_path(path)))
            if not sources and (not args.store or args.command == "collect"):
                sources = [(r["agent"], Path(r["path"])) for r in discover(args.home) if r["exists"]
                           and (not args.current or r["agent"] == "codex")]
            data = merge(*(collect(agent, path, args.device, args.account, args.session_id) for agent, path in sources))
            roots = [{"agent": agent, "path": str(path)} for agent, path in sources]
        # Validate everything before the ledger is written, so a failed invocation never changes history.
        mapping = None
        if args.attribution_map:
            from usage_attribution import apply_attribution
            mapping = json.loads(guarded_path(str(args.attribution_map)).read_text(encoding="utf-8-sig"))
            apply_attribution(dataset(), mapping)
        task_map = json.loads(guarded_path(str(args.task_map)).read_text(encoding="utf-8-sig")) if args.task_map else None
        if task_map is not None and (not isinstance(task_map, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in task_map.items())):
            raise ValueError("Task map must map session IDs to string labels")
        if args.session_id:
            candidate = data
            if args.store and Path(args.store).exists():
                ledger = Ledger(args.store)
                try:
                    candidate = merge(ledger.read(), data)
                finally:
                    ledger.close()
            # A context observation alone is enough for the session-context report.
            if not any(r.get("session_id") == args.session_id
                       for r in (*candidate["sessions"], *candidate["usage"], *candidate.get("contexts", []))):
                raise ValueError("Requested session was not found in the selected sources/history")
        if args.store:
            roots.append({"agent": "ledger", "path": str(args.store)})
            ledger = Ledger(args.store)
            try:
                ledger.add(data)
                data = ledger.read()
            finally:
                ledger.close()
        if mapping is not None:
            data = apply_attribution(data, mapping)
            if args.store:
                ledger = Ledger(args.store)
                try:
                    ledger.add({"schema_version": 1, "usage": data["usage"], "contexts": data["contexts"]})
                finally:
                    ledger.close()
        report = build_report(data, load_rates(args.rates), since=args.since, until=args.until, tz_name=args.timezone,
                              session_id=args.session_id, compare_since=args.compare_since, compare_until=args.compare_until,
                              share=args.share, complete_coverage=args.complete_coverage, task_map=task_map,
                              command=args.command if args.command in ("session", "usage", "demo") else None,
                              source_roots=roots)
        paths = {}
        if args.out or not args.store or args.command in ("usage", "session"):
            from usage_render import write_reports
            from usage_output import new_report_directory
            paths = write_reports(report, args.out.expanduser() if args.out else new_report_directory(), formats=formats)
        print(json.dumps({"summary": report["summary"], "artifacts": paths, "warnings": len(report["warnings"]),
                          "scope": report["scope"], "quota_observations": len(report["quotas"])}))
        return 0
    except (ValueError, OSError, json.JSONDecodeError, sqlite3.Error) as exc:
        # Never emit source contents, provider messages or raw JSON decoding excerpts.
        message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else type(exc).__name__
        print(json.dumps({"error": message}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
