"""Synthetic, hand-counted adapter regressions. No real agent data is read."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "agent-usage-analytics" / "scripts"))
from usage_collectors import collect

T0 = "2026-10-17T10:00:00Z"
T1 = "2026-10-17T10:01:00Z"
T2 = "2026-10-17T10:02:00Z"
T3 = "2026-10-17T10:03:00Z"
CANARY = "PRIVATE_CANARY_do_not_export_93261"


def cx_counts(inp, out=10, cache=0, write=0, reasoning=0):
    return {"input_tokens": inp, "output_tokens": out, "cached_input_tokens": cache,
            "cache_write_tokens": write, "reasoning_output_tokens": reasoning}


def meta(sid="child", **extra):
    return {"type": "session_meta", "timestamp": T0, "payload": {"id": sid, **extra}}


def turn(tid="t1", model="gpt-5", **extra):
    return {"type": "turn_context", "timestamp": T0,
            "payload": {"turn_id": tid, "model": model, **extra}}


def native(rid="r1", usage=None, at=T1, **extra):
    return {"type": "token_usage_record", "timestamp": at, "payload": {
        "response_id": rid, "thread_id": "child", "turn_id": "t1",
        "usage": usage or cx_counts(100), **extra}}


def snapshot(total, last=None, at=T1, **extra):
    return {"type": "event_msg", "timestamp": at, "payload": {"type": "token_count",
        "info": {"total_token_usage": total, "last_token_usage": last or total,
                 "model_context_window": 1000}, **extra}}


def compact(at=T2, **extra):
    return {"type": "compacted", "timestamp": at, "payload": extra}


def claude(mid="m1", rid="r1", inp=10, out=20, at=T1, **extra):
    usage = {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": 30,
             "cache_creation_input_tokens": 40}
    usage.update(extra.pop("usage", {}))
    return {"type": "assistant", "sessionId": "c1", "timestamp": at, "requestId": rid,
        "message": {"id": mid, "model": "claude-sonnet-4-5", "role": "assistant",
                    "usage": usage, "content": [{"type": "text", "text": CANARY}]}, **extra}


def api_hash(role, content):
    """Request-log key: SHA-256 of the sorted, compact {role, content} JSON."""
    return sha256(json.dumps({"role": role, "content": content}, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False).encode()).hexdigest()


def api_request(rid, tail, base=None, keep=0, shape="S"):
    return {"type": "api-request", "sessionId": "c1", "id": rid, "shapeHash": shape, "tail": tail,
            "keep": keep, "thread": {"type": "continue" if base else "create"}, **({"base": base} if base else {})}


def user_row(text, uuid):
    return {"type": "user", "sessionId": "c1", "timestamp": T0, "uuid": uuid,
            "message": {"role": "user", "content": text}}


def blob(role, content):
    return {"type": "api-request-blob", "sessionId": "c1", "hash": api_hash(role, content),
            "message": {"role": role, "content": content}}


def copilot_event(sid="p1", rid="r1", inp=100, at=T1):
    return [{"type": "session.start", "timestamp": T0, "data": {"sessionId": sid}},
        {"type": "model.model_call_success", "timestamp": at, "data": {
            "modelCall": {"model": "gpt-5", "request_id": rid}, "responseUsage": {
                "prompt_tokens": inp, "completion_tokens": 20, "details": {
                    "cached_tokens": 30, "cache_creation_tokens": 10, "reasoning_tokens": 5}}}}]


class CollectorTests(unittest.TestCase):
    def test_current_codex_native_cache_write_and_thread_total_names(self):
        first = cx_counts(100, 10)
        current = {"input_tokens": 200, "output_tokens": 20, "cached_input_tokens": 100,
                   "cache_write_input_tokens": 50, "reasoning_output_tokens": 5}
        total = {"input_tokens": 300, "output_tokens": 30, "cached_input_tokens": 100,
                 "cache_write_input_tokens": 50, "reasoning_output_tokens": 5}
        path = self.write("native.jsonl", [meta(), turn(), snapshot(first),
            native("r2", current, at=T2, thread_token_usage=total)])
        result = collect("codex", path)
        self.assertEqual(sum(r["input_tokens"] for r in result["usage"]), 300)
        self.assertEqual(result["usage"][0]["cache_write_tokens"], 50)
        self.assertTrue(result["usage"][0]["cache_write_reported"])

    def test_copilot_prompt_and_completion_details_match_observed_schema(self):
        rows = copilot_event()
        rows[1]["data"]["responseUsage"] = {"prompt_tokens": 100, "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 30, "cache_creation_tokens": 10},
            "completion_tokens_details": {"reasoning_tokens": 5}}
        result = collect("copilot", self.write("session-state/p1/events.jsonl", rows))
        row = result["usage"][0]
        self.assertEqual((row["cache_read_tokens"], row["cache_write_tokens"], row["reasoning_tokens"]), (30, 10, 5))

    def test_nested_grok_discovery_and_ended_at(self):
        self.json("sessions/encoded-project/session-1/usage.json", {"sessionId": "session-1", "turns": [
            {"turnNumber": 1, "endedAt": T1, "modelUsage": {"grok-sample": {"inputTokens": 100,
             "outputTokens": 10, "cachedReadTokens": 50, "cacheCreationTokens": 0, "reasoningTokens": 2,
             "totalTokens": 110, "modelCalls": 1}}}]})
        result = collect("grok", self.root)
        self.assertEqual(len(result["usage"]), 1)
        self.assertEqual(result["usage"][0]["timestamp"], "2026-10-17T10:01:00.000Z")

    def test_agy_documented_nested_event_envelope(self):
        rows = [{"event": "step_update", "step_update": {"conversation_id": "agy-1", "state": "DONE",
                  "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 0}}},
                {"event": "result", "result": {"conversation_id": "agy-1", "num_turns": 1,
                  "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 0}}},
                {"event": "result", "result": {"conversation_id": "agy-1", "num_turns": 2,
                  "usage": {"input_tokens": 150, "output_tokens": 20, "cache_read_tokens": 0}}}]
        result = collect("agy", self.write("agy.jsonl", rows))
        self.assertEqual(len(result["usage"]), 1)
        self.assertEqual(result["usage"][0]["input_tokens"], 150)
        self.assertEqual(result["usage"][0]["session_id"], "agy-1")

    def test_selected_claude_parent_includes_subagent_files(self):
        self.write("projects/project/c1.jsonl", [claude()])
        self.write("projects/project/c1/subagents/agent-sub.jsonl", [claude(mid="child", rid="child")])
        result = collect("claude", self.root, session="c1")
        self.assertEqual(len(result["usage"]), 2)
        self.assertEqual({r.get("parent_session_id") for r in result["usage"]}, {None, "c1"})

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, rows, bom=False, partial=False):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = "\r\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\r\n"
        if partial:
            text += '{"private":'
        path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode())
        return path

    def json(self, name, raw):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return path

    def codes(self, data):
        return {row["code"] for row in data["warnings"]}

    def sql(self, name="session-store.db", missing=False, wal=False):
        path = self.root / name
        conn = sqlite3.connect(path)
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
        if missing:
            conn.execute("CREATE TABLE assistant_usage_events (id TEXT, session_id TEXT)")
        else:
            conn.execute("CREATE TABLE assistant_usage_events (id TEXT, session_id TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, reasoning_tokens INTEGER, created_at TEXT)")
        conn.commit()
        return path, conn

    def sql_insert(self, conn, key="s1", sid="p1", inp=100):
        conn.execute("INSERT INTO assistant_usage_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (key, sid, "gpt-5", inp, 20, 30, 10, 5, T1))
        conn.commit()

    def test_codex_native_identity_models_timestamp_and_duplicates(self):
        rows = [meta(), turn(), native(), turn("t2", "gpt-6"),
                native("r2", cx_counts(200, 30, 50, 10, 7), at=T2, turn_id="t2")]
        self.write("sessions/2026/rollout-child.jsonl", rows)
        self.write("archived_sessions/rollout-child-copy.jsonl", rows)
        result = collect("codex", self.root)
        self.assertEqual(len(result["usage"]), 2)
        self.assertEqual(sum(r["input_tokens"] for r in result["usage"]), 300)
        record = result["usage"][1]
        self.assertEqual(record["model"], "gpt-6")
        self.assertFalse(record["model_inferred"])
        self.assertEqual(record["timestamp"], "2026-10-17T10:02:00.000Z")
        self.assertEqual(record["output_tokens"], 30)
        self.assertEqual(record["reasoning_tokens"], 7)
        self.assertEqual(record["cache_write_tokens"], 10)
        self.assertEqual([r["id"] for r in result["usage"]],
                         [r["id"] for r in collect("codex", self.root)["usage"]])

    def test_codex_native_model_forward_join_and_inferred_fallback(self):
        path = self.write("native.jsonl", [meta(), turn(), native(turn_id="later"),
                                          turn("later", "gpt-6"), native("r2", turn_id="missing")])
        data = collect("codex", path)
        self.assertEqual(data["usage"][0]["model"], "gpt-6")
        self.assertFalse(data["usage"][0]["model_inferred"])
        self.assertTrue(data["usage"][1]["model_inferred"])

    def test_codex_legacy_duplicates_and_cumulative_delta(self):
        first = cx_counts(100, 10, 20)
        path = self.write("old.jsonl", [meta(), turn(), snapshot(first), snapshot(first, at=T2),
            snapshot(cx_counts(250, 30, 50), cx_counts(150, 20, 30), at=T3)])
        data = collect("codex", path)
        self.assertEqual([r["input_tokens"] for r in data["usage"]], [100, 150])
        self.assertEqual([r["cache_read_tokens"] for r in data["usage"]], [20, 30])
        self.assertEqual(data["contexts"][0]["used_tokens"], 170)
        self.assertEqual(data["contexts"][0]["provider_percent"], None)

    def test_codex_legacy_rotated_sources_do_not_double_count(self):
        from usage_accounting import merge
        first = self.write("a/run1.jsonl", [meta(), turn(), snapshot(cx_counts(100, 10, 20), at=T1)])
        rotated = self.write("b/run2.jsonl", [meta(), turn(), snapshot(cx_counts(100, 10, 20), at=T2),
            snapshot(cx_counts(150, 15, 30), cx_counts(50, 5, 10), at=T3)])
        later_only = self.write("c/run3.jsonl", [meta(), turn(), snapshot(cx_counts(150, 15, 30), at=T3)])
        for other in (rotated, later_only):
            rows = merge(collect("codex", first), collect("codex", other))["usage"]
            self.assertEqual(sum(r["input_tokens"] for r in rows), 150, other.name)
            self.assertEqual(sum(r["cache_read_tokens"] for r in rows), 30, other.name)
            self.assertEqual(sum(r["output_tokens"] for r in rows), 15, other.name)
        merged = merge(collect("codex", first), collect("codex", rotated))
        self.assertIn("legacy_cross_source_reconciled", self.codes(merged))

    def test_codex_legacy_reconciliation_survives_the_ledger(self):
        from usage_store import Ledger
        first = self.write("a/run1.jsonl", [meta(), turn(), snapshot(cx_counts(100, 10, 20, 4, 2), at=T1)])
        later_only = self.write("c/run3.jsonl", [meta(), turn(), snapshot(cx_counts(150, 15, 30, 6, 3), at=T3)])
        store = self.root / "history.sqlite"
        for path in (first, later_only):
            ledger = Ledger(store)
            try:
                ledger.add(collect("codex", path))
            finally:
                ledger.close()
        ledger = Ledger(store)
        try:
            rows = ledger.read()["usage"]
        finally:
            ledger.close()
        self.assertEqual(sum(r["input_tokens"] for r in rows), 150)
        self.assertEqual(sum(r["cache_read_tokens"] for r in rows), 30, "cache totals must be stored to re-derive deltas")
        self.assertEqual(sum(r["cache_write_tokens"] for r in rows), 6)
        self.assertEqual(sum(r["reasoning_tokens"] for r in rows), 3)

    def test_codex_mixed_reconciled_transition(self):
        path = self.write("mixed.jsonl", [meta(), turn(), snapshot(cx_counts(100, 10)),
            native(usage=cx_counts(200, 20), at=T2, thread_total=cx_counts(300, 30)),
            snapshot(cx_counts(300, 30), cx_counts(200, 20), at=T3)])
        data = collect("codex", path)
        self.assertEqual(sum(r["input_tokens"] for r in data["usage"]), 300)
        self.assertEqual(len(data["usage"]), 2)
        self.assertNotIn("native_legacy_overlap_unresolved", self.codes(data))

    def test_codex_mixed_unknown_transition_excludes_legacy(self):
        path = self.write("mixed.jsonl", [meta(), turn(), snapshot(cx_counts(100)), native()])
        data = collect("codex", path)
        self.assertEqual(len(data["usage"]), 1)
        self.assertIn("native_legacy_overlap_unresolved", self.codes(data))

    def test_codex_last_metadata_owns_replayed_file(self):
        path = self.write("replay.jsonl", [meta("parent"), snapshot(cx_counts(100)),
            meta("child", forked_from_id="parent"), turn(), snapshot(cx_counts(100)),
            snapshot(cx_counts(150, 20), cx_counts(50, 10), at=T2)])
        data = collect("codex", path)
        self.assertEqual(len(data["usage"]), 1)
        self.assertEqual(data["usage"][0]["input_tokens"], 50)
        self.assertEqual(data["usage"][0]["session_id"], "child")
        # A plain fork is a branch that names its ancestor, not a subagent of it (ADR-002).
        self.assertEqual(data["sessions"][0]["parent_session_id"], None)
        self.assertEqual((data["sessions"][0]["role"], data["sessions"][0]["ancestor_session_id"]), ("branch", "parent"))

    def test_codex_unknown_fork_excludes_unattributable_snapshots(self):
        path = self.write("fork.jsonl", [meta(forked_from_id="parent"), snapshot(cx_counts(500)),
            snapshot(cx_counts(550, 20), cx_counts(50, 10), at=T2)])
        data = collect("codex", path)
        self.assertEqual(data["usage"], [])
        self.assertIn("fork_baseline_unknown", self.codes(data))

    def test_codex_parent_payload_matching_excludes_replay_after_child_metadata(self):
        self.write("sessions/parent.jsonl", [meta("parent"), snapshot(cx_counts(100)), snapshot(cx_counts(500), at=T2)])
        child = self.write("sessions/child.jsonl", [meta(forked_from_id="parent"), snapshot(cx_counts(100)),
            snapshot(cx_counts(500), at=T2), snapshot(cx_counts(550, 20), cx_counts(50, 10), at=T3)])
        data = collect("codex", child)
        self.assertEqual([r["input_tokens"] for r in data["usage"]], [50])
        self.assertIn("inherited_legacy_snapshot_excluded", self.codes(data))

    def test_codex_reset_requires_fresh_equals_total(self):
        path = self.write("resets.jsonl", [meta(), snapshot(cx_counts(100)),
            snapshot(cx_counts(20, 2), at=T2),
            snapshot(cx_counts(10, 1), cx_counts(5, 1), at=T3)])
        data = collect("codex", path)
        self.assertEqual([r["input_tokens"] for r in data["usage"]], [100, 20])
        self.assertIn("counter_reset_reconciled", self.codes(data))
        self.assertIn("counter_reset_unknown_baseline", self.codes(data))

    def test_codex_compaction_replaces_inventory_and_invalidates_anchor(self):
        item = {"type": "response_item", "timestamp": T0, "payload": {
            "type": "message", "role": "user", "content": "x" * 100}}
        path = self.write("compact.jsonl", [meta(), turn(), item, native(), compact()])
        ctx = collect("codex", path)["contexts"][0]
        self.assertIsNone(ctx["used_tokens"])
        self.assertEqual(ctx["categories"], [])
        self.assertEqual(ctx["retention_status"], "unknown-after-compaction")
        replacement = [{"type": "message", "role": "user", "content": "short"}]
        path = self.write("replace.jsonl", [meta(), turn(), item, native(),
            compact(replacement_history=replacement), native("r2", at=T3)])
        ctx = collect("codex", path)["contexts"][0]
        self.assertEqual(ctx["categories"][0]["characters"], 5)
        self.assertEqual(ctx["used_tokens"], 110)
        self.assertEqual(ctx["compactions"], 1)

    def test_codex_base_instructions_not_counted_twice(self):
        path = self.write("base.jsonl", [meta(base_instructions={"text": "same"}), turn(),
            {"type": "response_item", "payload": {"type": "message", "role": "developer",
                                                   "content": [{"type": "input_text", "text": "same"}]}}, native()])
        self.assertEqual(collect("codex", path)["contexts"][0]["categories"][0]["characters"], 4)

    def test_codex_quota_survives_identical_snapshots(self):
        limit = {"primary": {"used_percent": 20, "window_minutes": 300, "resets_at": 1792231200}}
        path = self.write("quota.jsonl", [meta(), snapshot(cx_counts(100), rate_limits=limit),
            snapshot(cx_counts(100), at=T2, rate_limits=limit)])
        data = collect("codex", path)
        self.assertEqual(len(data["usage"]), 1)
        self.assertEqual(len(data["quotas"]), 2)
        self.assertEqual(data["quotas"][0]["window_minutes"], 300)
        self.assertNotEqual(data["quotas"][0]["id"], data["quotas"][1]["id"])

    def test_codex_tool_result_join_and_skill_detection(self):
        items = [{"type": "function_call", "call_id": "a", "name": "read_file",
                  "arguments": {"path": "/generic/skills/example/SKILL.md"}},
                 {"type": "function_call", "call_id": "b", "name": "shell", "arguments": CANARY},
                 {"type": "function_call_output", "call_id": "b", "output": "bb"},
                 {"type": "function_call_output", "call_id": "a", "output": "aaa"},
                 {"type": "function_call", "call_id": "s", "name": "Skill", "arguments": '{"skill":"example"}'}]
        path = self.write("tools.jsonl", [meta(), *({"type": "response_item", "payload": p} for p in items), native()])
        data = collect("codex", path)
        tools = {r["name"]: r for r in data["tools"] if r["kind"] == "tool"}
        self.assertEqual(tools["read_file"]["result_chars"], 3)
        self.assertEqual(tools["shell"]["result_chars"], 2)
        self.assertEqual(len([r for r in data["tools"] if r["kind"] == "skill"]), 2)
        self.assertNotIn(CANARY, json.dumps(data))

    def test_claude_pair_key_maxima_and_global_deduplication(self):
        rows = [claude(out=3), claude(out=20), claude(rid="r2", inp=50, out=5)]
        self.write("projects/p/c1.jsonl", rows)
        self.write("projects/p/copy.jsonl", rows)
        data = collect("claude", self.root)
        self.assertEqual(len(data["usage"]), 2)
        self.assertEqual(sum(r["input_tokens"] for r in data["usage"]), 200)
        self.assertEqual(sum(r["output_tokens"] for r in data["usage"]), 25)
        self.assertIsNone(data["contexts"][0]["window_tokens"])
        self.assertNotIn(CANARY, json.dumps(data))

    def test_claude_cache_ttl_and_server_search_requests(self):
        path = self.write("c.jsonl", [claude(usage={"cache_creation": {
            "ephemeral_5m_input_tokens": 15, "ephemeral_1h_input_tokens": 25},
            "server_tool_use": {"web_search_requests": 2}}), claude(mid="m2", rid="r2")])
        rows = collect("claude", path)["usage"]
        self.assertEqual(rows[0]["cache_write_5m_tokens"], 15)
        self.assertEqual(rows[0]["cache_write_1h_tokens"], 25)
        self.assertEqual(rows[0]["web_search_requests"], 2)
        self.assertIsNone(rows[1]["cache_write_5m_tokens"])

    def test_claude_synthetic_and_subagent_summary_ignored(self):
        synth = claude()
        synth["message"]["model"] = "<synthetic>"
        path = self.write("projects/p/c1/subagents/agent-a.jsonl", [claude(), synth,
            {"type": "subagent_completed", "total_tokens": 99999}])
        data = collect("claude", path)
        self.assertEqual(len(data["usage"]), 1)
        self.assertEqual(data["usage"][0]["session_id"], "agent-a")
        self.assertEqual(data["sessions"][0]["parent_session_id"], "c1")

    def test_claude_postcompaction_unknown_without_request(self):
        path = self.write("compact.jsonl", [claude(), {"type": "system", "sessionId": "c1",
            "timestamp": T2, "subtype": "compact_boundary"}])
        ctx = collect("claude", path)["contexts"][0]
        self.assertIsNone(ctx["used_tokens"])
        self.assertEqual(ctx["compactions"], 1)

    def test_copilot_modern_events_and_checkpoint_not_additive(self):
        path = self.write("events.jsonl", copilot_event() + [{"type": "session.usage_checkpoint",
            "data": {"input_tokens": 99999}}])
        data = collect("copilot", path)
        self.assertEqual(len(data["usage"]), 1)
        self.assertEqual(data["usage"][0]["input_tokens"], 100)
        self.assertEqual(data["usage"][0]["cache_read_tokens"], 30)
        self.assertIn("checkpoint_crosscheck_only", self.codes(data))
        self.assertIn("checkpoint_exceeds_requests", self.codes(data), "99999 checkpoint vs 100 collected")

    def test_copilot_matching_checkpoint_is_not_a_gap(self):
        path = self.write("events.jsonl", copilot_event() + [{"type": "session.usage_checkpoint",
            "data": {"prompt_tokens": 100, "completion_tokens": 20}}])
        self.assertNotIn("checkpoint_exceeds_requests", self.codes(collect("copilot", path)))

    def test_copilot_sql_jsonl_no_double_count_and_orphan_coverage(self):
        self.write("session-state/p1/events.jsonl", copilot_event())
        _, conn = self.sql()
        self.sql_insert(conn)
        self.sql_insert(conn, "s2", "sql-only", 200)
        conn.close()
        data = collect("copilot", self.root)
        self.assertEqual(len(data["usage"]), 2)
        self.assertEqual(sum(r["input_tokens"] for r in data["usage"]), 300)
        self.assertIn("sql_jsonl_alternative_excluded", self.codes(data))
        self.assertIn("sql_only_session_coverage", self.codes(data))

    def test_copilot_sql_jsonl_discrepancy_numeric_evidence(self):
        self.write("session-state/p1/events.jsonl", copilot_event(inp=50))
        _, conn = self.sql()
        self.sql_insert(conn)
        conn.close()
        data = collect("copilot", self.root)
        self.assertEqual(data["usage"][0]["input_tokens"], 100)
        self.assertIn("sql_jsonl_discrepancy", self.codes(data))
        evidence = next(r for r in data["warnings"] if r["code"] == "sql_jsonl_discrepancy")
        self.assertEqual(evidence["sql_rows"], 1)
        self.assertEqual(evidence["jsonl_rows"], 1)

    def test_copilot_wal_snapshot_is_current_and_read_only(self):
        path, conn = self.sql(wal=True)
        self.sql_insert(conn, inp=321)
        self.assertTrue(Path(str(path) + "-wal").is_file())
        before = path.read_bytes()
        data = collect("copilot", path)
        self.assertEqual(data["usage"][0]["input_tokens"], 321)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(conn.execute("SELECT count(*) FROM assistant_usage_events").fetchone()[0], 1)
        conn.close()

    def test_copilot_missing_schema_warns(self):
        path, conn = self.sql(missing=True)
        conn.close()
        data = collect("copilot", path)
        self.assertEqual(data["usage"], [])
        self.assertIn("unsupported_sql_schema", self.codes(data))

    def test_copilot_session_filter(self):
        self.write("session-state/p1/events.jsonl", copilot_event())
        _, conn = self.sql()
        self.sql_insert(conn)
        self.sql_insert(conn, "s2", "sql-only", 200)
        conn.close()
        data = collect("copilot", self.root, session="sql-only")
        self.assertEqual([r["session_id"] for r in data["usage"]], ["sql-only"])

    def test_grok_turns_are_inclusive_and_summary_is_not_added(self):
        self.json("sessions/g1/usage.json", {"sessionId": "g1", "updatedAt": T2,
            "inputTokens": 999999, "turns": [{"turnId": "t1", "timestamp": T1,
                "modelUsage": {"grok-4": {"inputTokens": 100, "outputTokens": 20,
                    "cachedReadTokens": 30, "cacheCreationTokens": 10,
                    "reasoningTokens": 5, "totalTokens": 120, "modelCalls": 2}}}]})
        self.json("sessions/g1/signals.json", {"sessionId": "g1", "updatedAt": T2,
            "contextTokensUsed": 75, "contextWindowTokens": 1000, "compactionCount": 2,
            "prompt": CANARY})
        data = collect("grok", self.root)
        self.assertEqual(len(data["usage"]), 1)
        self.assertEqual(data["usage"][0]["input_tokens"], 100)
        self.assertEqual(data["usage"][0]["request_count"], 2)
        self.assertEqual(data["usage"][0]["unit"], "turn")
        self.assertEqual(data["contexts"][0]["used_tokens"], 75)
        self.assertEqual(data["contexts"][0]["window_tokens"], 1000)
        self.assertNotIn(CANARY, json.dumps(data))

    def test_grok_no_turns_does_not_claim_summary(self):
        path = self.json("usage.json", {"sessionId": "g1", "inputTokens": 99999})
        data = collect("grok", path)
        self.assertEqual(data["usage"], [])
        self.assertIn("grok_aggregate_unavailable_without_turns", self.codes(data))

    def test_agy_prefers_final_cumulative_without_time(self):
        rows = [{"type": "step_update", "conversation_id": "a1", "state": "DONE",
                 "usage": {"input_tokens": 50, "output_tokens": 5}},
                {"type": "result", "conversation_id": "a1", "usage": {"input_tokens": 50, "output_tokens": 5}},
                {"type": "result", "conversation_id": "a1", "usage": {"input_tokens": 150, "output_tokens": 15}}]
        path = self.write("export.jsonl", rows)
        data = collect("agy", path)
        self.assertEqual(len(data["usage"]), 1)
        self.assertEqual(data["usage"][0]["input_tokens"], 150)
        self.assertEqual(data["usage"][0]["unit"], "session")
        self.assertIsNone(data["usage"][0]["timestamp"])

    def test_agy_timed_cumulative_deltas_and_reset(self):
        path = self.write("export.jsonl", [{"type": "result", "conversation_id": "a1",
            "timestamp": at, "usage": {"input_tokens": inp, "output_tokens": out}}
            for at, inp, out in [(T1, 50, 5), (T2, 150, 15), (T3, 20, 2)]])
        data = collect("agy", path)
        self.assertEqual([r["input_tokens"] for r in data["usage"]], [50, 100, 20])
        self.assertIn("agy_cumulative_reset", self.codes(data))

    def test_agy_cache_ambiguity_and_explicit_semantics(self):
        path = self.json("export.json", {"conversation_id": "a1", "usage": {
            "input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 500,
            "thinking_tokens": 7, "total_tokens": 120}})
        data = collect("agy", path)
        self.assertIsNone(data["usage"][0]["input_tokens"])
        self.assertEqual(data["usage"][0]["output_tokens"], 20)
        self.assertEqual(data["usage"][0]["reasoning_tokens"], 7)
        self.assertIn("agy_cache_semantics_ambiguous", self.codes(data))
        path = self.json("explicit.json", {"conversation_id": "a1", "usage": {
            "input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 500,
            "input_includes_cache": False}})
        self.assertEqual(collect("agy", path)["usage"][0]["input_tokens"], 600)

    def test_agy_done_steps_only_and_directory_rejected(self):
        path = self.write("steps.jsonl", [{"type": "step_update", "state": state,
            "conversation_id": "a1", "step_id": str(i),
            "usage": {"input_tokens": 10, "output_tokens": 2}}
            for i, state in enumerate(["RUNNING", "DONE", "DONE"])])
        self.assertEqual(sum(r["input_tokens"] for r in collect("agy", path)["usage"]), 20)
        self.assertIn("explicit_export_required", self.codes(collect("agy", self.root)))

    def test_bom_crlf_unicode_partial_and_no_raw_content(self):
        path = self.write("sesje/zażółć.jsonl", [meta(base_instructions={"text": CANARY}),
            turn(), {"type": "response_item", "payload": {"type": "message", "role": "user",
                "content": [{"type": "input_text", "text": CANARY},
                            {"type": "input_image", "image_url": CANARY * 100}]}}, native()],
            bom=True, partial=True)
        data = collect("codex", path)
        self.assertEqual(len(data["usage"]), 1)
        self.assertEqual(data["sources"][0]["malformed_rows"], 1)
        self.assertIn("malformed_or_partial_line", self.codes(data))
        self.assertNotIn(CANARY, json.dumps(data))
        self.assertNotIn(str(self.root), json.dumps(data))
        self.assertEqual(sum(c["characters"] for c in data["contexts"][0]["categories"]), len(CANARY) * 2)

    def test_bounded_discovery_and_unsupported_agent(self):
        self.write("unrelated/private.jsonl", [meta(), native()])
        self.assertEqual(collect("codex", self.root)["usage"], [])
        with self.assertRaises(ValueError):
            collect("unknown", self.root)

    def test_codex_postcompact_quota_snapshot_cannot_restore_old_context(self):
        for with_native in (False, True):
            with self.subTest(native=with_native):
                rows = [meta(), turn(), snapshot(cx_counts(100))]
                if with_native:
                    rows.append(native(at=T1))
                rows += [compact(), snapshot(cx_counts(100), at=T3)]
                path = self.write("postcompact.jsonl", rows)
                self.assertIsNone(collect("codex", path)["contexts"][0]["used_tokens"])

    def test_codex_replayed_snapshot_is_not_a_new_context_request(self):
        path = self.write("fork.jsonl", [meta("parent"), snapshot(cx_counts(100)),
            meta("child", forked_from_id="parent"), snapshot(cx_counts(100), at=T2)])
        data = collect("codex", path)
        self.assertEqual(data["usage"], [])
        self.assertIsNone(data["contexts"][0]["used_tokens"])

    def test_codex_native_capacity_snapshot_preserves_request_time(self):
        path = self.write("capacity.jsonl", [meta(), turn(), native(),
            snapshot(cx_counts(100), at=T2)])
        ctx = collect("codex", path)["contexts"][0]
        self.assertEqual(ctx["observed_at"], "2026-10-17T10:01:00.000Z")
        self.assertEqual(ctx["window_tokens"], 1000)

    def test_codex_unknown_inventory_stays_unknown_after_new_request(self):
        path = self.write("unknown.jsonl", [meta(), turn(), native(), compact(), native("r2", at=T3)])
        ctx = collect("codex", path)["contexts"][0]
        self.assertEqual(ctx["used_tokens"], 110)
        self.assertEqual(ctx["retention_status"], "unknown-after-compaction")

    def test_codex_tool_result_join_across_rotated_files(self):
        self.write("sessions/a.jsonl", [meta(), {"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": "call", "output": "1234567"}}])
        self.write("sessions/b.jsonl", [meta(), {"type": "response_item", "payload": {
            "type": "function_call", "call_id": "call", "name": "read_file", "arguments": "{}"}}])
        tools = collect("codex", self.root)["tools"]
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0]["name"], "read_file")
        self.assertEqual(tools[0]["result_chars"], 7)
        self.assertEqual(tools[0]["argument_chars"], 2)

    def test_codex_base_instructions_embedded_in_developer_message(self):
        path = self.write("base-long.jsonl", [meta(base_instructions="instructions"), turn(),
            {"type": "response_item", "payload": {"type": "message", "role": "developer",
                                                   "content": "prefix instructions suffix"}}, native()])
        ctx = collect("codex", path)["contexts"][0]
        self.assertEqual(sum(c["characters"] for c in ctx["categories"]), len("prefix instructions suffix"))
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(chars["system_prompt"], len("instructions"), "embedded base text is the system prompt")
        self.assertEqual(chars["instructions"], len("prefix  suffix"))

    def test_codex_base_instructions_survive_compaction(self):
        replacement = [{"type": "message", "role": "developer", "content": "pre BASE post"}]
        path = self.write("base-compact.jsonl", [meta(base_instructions={"text": "BASE"}), turn(), native(),
            compact(replacement_history=replacement), native("r2", at=T3)])
        chars = {c["name"]: c["characters"] for c in collect("codex", path)["contexts"][0]["categories"]}
        self.assertEqual(chars["system_prompt"], len("BASE"), "base prompt is still recognized after compaction")
        self.assertEqual(chars["instructions"], len("pre  post"))

    def test_codex_embedded_base_keeps_its_tag_categories(self):
        base = "BASE<tools>schema</tools>"
        path = self.write("base-tools.jsonl", [meta(base_instructions=base), turn(),
            {"type": "response_item", "payload": {"type": "message", "role": "developer",
                                                   "content": "pre " + base}}, native()])
        chars = {c["name"]: c["characters"] for c in collect("codex", path)["contexts"][0]["categories"]}
        self.assertEqual(chars["tool_schemas"], len("<tools>schema</tools>"))
        self.assertEqual(chars["system_prompt"], len("BASE"))
        self.assertEqual(chars["instructions"], len("pre "))

    def test_codex_base_split_across_parts_stays_system_prompt(self):
        path = self.write("base-split.jsonl", [meta(base_instructions="Read files before editing."), turn(),
            {"type": "response_item", "payload": {"type": "message", "role": "developer", "content": [
                {"type": "input_text", "text": "Read files "}, {"type": "input_text", "text": "before editing."}]}},
            native()])
        chars = {c["name"]: c["characters"] for c in collect("codex", path)["contexts"][0]["categories"]}
        self.assertEqual(chars, {"system_prompt": len("Read files before editing.")})

    def test_assistant_reply_quoting_a_tag_stays_a_reply(self):
        reply = "Example: <task-notification>done</task-notification>"
        rows = [{"type": "assistant", "sessionId": "c1", "timestamp": T0, "uuid": "a1",
                 "message": {"role": "assistant", "content": [{"type": "text", "text": reply}]}}, claude(at=T1)]
        chars = {c["name"]: c["characters"] for c in collect("claude", self.write("quote.jsonl", rows))["contexts"][0]["categories"]}
        self.assertNotIn("subagent_reports", chars)
        self.assertGreaterEqual(chars["assistant_messages"], len(reply))

    def test_context_message_subtypes_for_the_grid(self):
        reminder = "<system-reminder>be careful</system-reminder>"
        memory = "<system-reminder>Contents of /repo/AGENTS.md: rules</system-reminder>"
        local = "<system-reminder>Contents of /repo/CLAUDE.local.md (private): mine</system-reminder>"
        skills = "<system-reminder>The following skills are available for use</system-reminder>"
        report = "<task-notification>done</task-notification>"
        rows = [
            {"type": "user", "sessionId": "c1", "timestamp": T0, "uuid": "u1",
             "message": {"role": "user", "content": "hi " + reminder + memory + local + skills + report}},
            {"type": "api-request-blob", "sessionId": "c1", "timestamp": T0, "uuid": "s1",
             "message": {"role": "system", "content": [{"type": "text", "text": "SYSTEM"}]}},
            {"type": "assistant", "sessionId": "c1", "timestamp": T0, "uuid": "a1",
             "message": {"role": "assistant", "content": [
                 {"type": "tool_use", "id": "call-agent", "name": "Agent", "input": {"prompt": "x"}},
                 {"type": "tool_use", "id": "call-read", "name": "Read", "input": {"file": "y"}}]}},
            {"type": "user", "sessionId": "c1", "timestamp": T0, "uuid": "u2",
             "message": {"role": "user", "content": [
                 {"type": "tool_result", "tool_use_id": "call-agent", "content": "REPORT"},
                 {"type": "tool_result", "tool_use_id": "call-read", "content": "FILE"}]}},
            claude(at=T1)]
        ctx = collect("claude", self.write("subtypes.jsonl", rows))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(chars["harness_reminders"], len(reminder))
        self.assertEqual(chars["instructions"], len(memory) + len(local), "any memory file, not only AGENTS/CLAUDE.md")
        self.assertEqual(chars["skill_catalog"], len(skills))
        self.assertEqual(chars["subagent_reports"], len(report) + len("REPORT"))
        self.assertEqual(chars["tool_results"], len("FILE"))
        self.assertNotIn("system_prompt", chars, "a request-log blob is not a conversation message")
        self.assertEqual(chars["user_messages"], len("hi "))

    def request_log_rows(self):
        shape = {"type": "api-request-shape", "sessionId": "c1", "shapeHash": "S", "shape": {
            "system": [{"type": "text", "text": "SYSTEM-PROMPT"}],
            "tools": [{"name": "Bash", "description": "run", "input_schema": {"type": "object"}},
                      {"name": "mcp__docs__search", "description": "find", "input_schema": {}},
                      {"name": "mcp__web__fetch", "description": "get", "input_schema": {}, "defer_loading": True}]}}
        system = [{"type": "text", "text": "Contents of /r/CLAUDE.md: rules"},
                  {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": {
                      "name": "mcp__docs__lookup", "description": "look", "input_schema": {}}}}]
        reference = [{"type": "tool_reference", "tool_name": "mcp__web__fetch"}]
        first, second = claude(rid="q1", requestRef="R1"), claude("m2", "q2", at=T2, requestRef="R2")
        first_hash = api_hash("assistant", first["message"]["content"])
        hello = api_hash("user", [{"type": "text", "text": "hello"}])
        again = api_hash("user", [{"type": "text", "text": "again"}])
        return [shape, user_row("hello", "u1"), api_request("R1", [api_hash("system", system), hello]),
                blob("system", system), first, user_row("again", "u2"),
                api_request("R2", [first_hash, again, api_hash("user", reference)], base="R1", keep=2),
                # Each request repeats its blobs; neither copy is a new message.
                blob("system", system), blob("user", [{"type": "text", "text": "again"}]), blob("user", reference),
                second]

    def test_claude_request_log_is_exact_and_never_accumulates(self):
        ctx = collect("claude", self.write("log.jsonl", self.request_log_rows()))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(chars, {
            "system_prompt": len("SYSTEM-PROMPT"),
            "tool_schemas": len("Bash") + len("run") + len('{"type":"object"}'),
            "mcp_tools:docs": (len("mcp__docs__search") + len("find") + 2) + (len("mcp__docs__lookup") + len("look") + 2),
            "mcp_tools:web": len("mcp__web__fetch") + len("get") + 2,
            "instructions": len("Contents of /r/CLAUDE.md: rules"),
            "user_messages": len("hello") + len("again"),
            "assistant_messages": len(CANARY)})
        self.assertEqual({c["quality"] for c in ctx["categories"]}, {"reconstructed"})
        self.assertEqual((ctx["composition_source"], ctx["request_log_messages"], ctx["deferred_tools"]),
                         ("request_log", 5, 0), "the referenced deferred tool counts once, as loaded")

    def test_claude_repeated_requests_do_not_grow_the_system_prompt(self):
        rows = self.request_log_rows()
        # A third request with the same shape and no new messages.
        rows += [api_request("R3", [], base="R2", keep=5), claude("m3", "q3", at=T3, requestRef="R3")]
        ctx = collect("claude", self.write("again.jsonl", rows))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(chars["system_prompt"], len("SYSTEM-PROMPT"))
        self.assertEqual(chars["instructions"], len("Contents of /r/CLAUDE.md: rules"))
        self.assertEqual(chars["user_messages"], len("hello") + len("again"))

    def test_claude_unresolved_request_message_falls_back_to_visible_rows(self):
        rows = self.request_log_rows()
        # The "again" message does not resolve (for example a hash from another Claude Code version).
        again = api_hash("user", [{"type": "text", "text": "again"}])
        rows[6]["tail"] = ["0" * 64 if h == again else h for h in rows[6]["tail"]]
        rows[8] = blob("user", [{"type": "text", "text": "unrelated"}])
        ctx = collect("claude", self.write("partial.jsonl", rows))["contexts"][0]
        by_name = {c["name"]: c for c in ctx["categories"]}
        self.assertEqual(ctx["composition_source"], "request_log_partial")
        self.assertEqual(ctx["request_log_unresolved_messages"], 1)
        self.assertEqual(by_name["system_prompt"]["quality"], "reconstructed")
        self.assertEqual(by_name["user_messages"]["quality"], "estimated", "visible rows exceed the resolved text")
        self.assertEqual(by_name["user_messages"]["characters"], len("hello") + len("again"), "rows, not blob copies")
        self.assertEqual(by_name["instructions"]["quality"], "reconstructed")
        self.assertEqual(ctx["deferred_tools"], 0, "a reference in a resolved message still loads its tool")
        self.assertIn("mcp_tools:web", by_name)

    def test_claude_partial_request_log_never_counts_one_text_twice(self):
        # PR #40 review 1.2: the same memory file in a system blob and in a visible reminder row.
        memory = "Contents of /repo/CLAUDE.md: rules"
        system = [{"type": "text", "text": memory}]
        reminder = "<system-reminder>" + memory + "</system-reminder>"
        rows = [user_row(reminder, "u1"),
                api_request("R1", [api_hash("system", system), "f" * 64]), blob("system", system),
                claude(rid="q1", requestRef="R1")]
        ctx = collect("claude", self.write("overlap.jsonl", rows))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(ctx["composition_source"], "request_log_partial")
        self.assertEqual(chars["instructions"], len(reminder), "the larger source, never the sum")

    def test_claude_system_text_sections(self):
        text = ("Note: /a was read before the last conversation was summarized.\n\n"
                "Base directory for this skill: /s\n\n# Skill\n\nbody\n\n"
                "# MCP Server Instructions\n\n## srv\n\nuse it\n\n# Environment\ncwd")
        from usage_common import classify_system_text
        parts = classify_system_text(text)
        self.assertEqual(sum(parts.values()), len(text))
        self.assertEqual(parts["harness_reminders"], len("Note: /a was read before the last conversation was summarized."))
        self.assertEqual(parts["environment"], len("\n\n# Environment\ncwd"))
        self.assertEqual(parts["mcp_instructions"], len("\n\n# MCP Server Instructions\n\n## srv\n\nuse it"))

    def test_claude_title_precedence_and_fallback(self):
        ai = {"type": "ai-title", "sessionId": "c1", "aiTitle": "Generated title"}
        custom = {"type": "custom-title", "sessionId": "c1", "customTitle": "  My\nrename  "}
        later_ai = {"type": "ai-title", "sessionId": "c1", "aiTitle": "Newer generated title"}
        session = collect("claude", self.write("t.jsonl", [ai, custom, claude(), later_ai]))["sessions"][0]
        self.assertEqual((session["title"], session["title_source"]), ("My rename", "custom"))
        session = collect("claude", self.write("t2.jsonl", [ai, claude(), later_ai]))["sessions"][0]
        self.assertEqual((session["title"], session["title_source"]), ("Newer generated title", "ai"))
        session = collect("claude", self.write("t3.jsonl", [claude()]))["sessions"][0]
        self.assertIsNone(session["title"])
        self.write("projects/p/c1/subagents/agent-x.jsonl", [ai, claude(mid="s", rid="s")])
        sub = collect("claude", self.root / "projects/p/c1/subagents/agent-x.jsonl")["sessions"][0]
        self.assertIsNone(sub["title"], "a subagent does not inherit its parent's title")

    def test_codex_thread_name_from_session_index_inside_root(self):
        self.write("sessions/2026/10/17/rollout-child.jsonl", [meta(), turn(), native()])
        self.write("session_index.jsonl", [
            {"id": "child", "thread_name": "Later name", "updated_at": "2026-10-17T11:00:00Z"},
            {"id": "child", "thread_name": "Old name", "updated_at": "2026-10-17T10:00:00Z"},
            {"id": "other", "thread_name": "Unrelated", "updated_at": "2026-10-17T10:00:00Z"}])
        session = collect("codex", self.root)["sessions"][0]
        self.assertEqual((session["title"], session["title_source"]), ("Later name", "thread_name"))
        narrower = collect("codex", self.root / "sessions")["sessions"][0]
        self.assertIsNone(narrower["title"], "the index outside the selected root is not read")

    def test_codex_inter_agent_messages_are_subagent_reports(self):
        path = self.write("agents.jsonl", [meta(), turn(),
            {"type": "response_item", "payload": {"type": "agent_message", "author": "worker",
                "content": [{"type": "text", "text": "FINDINGS"}, {"type": "x", "encrypted_content": "zzzz"}]}},
            native()])
        chars = {c["name"]: c["characters"] for c in collect("codex", path)["contexts"][0]["categories"]}
        self.assertEqual(chars, {"subagent_reports": len("FINDINGS")})

    def test_claude_missing_counters_stay_unknown(self):
        row = claude()
        del row["message"]["usage"]["cache_creation_input_tokens"]
        path = self.write("missing.jsonl", [row])
        record = collect("claude", path)["usage"][0]
        self.assertIsNone(record["cache_write_tokens"])
        self.assertIsNone(record["input_tokens"])

    def test_claude_explicit_capacity_not_model_guess(self):
        path = self.write("explicit-window.jsonl", [claude(context_window={"context_window_size": 200000})])
        self.assertEqual(collect("claude", path)["contexts"][0]["window_tokens"], 200000)

    def test_claude_capacity_resets_when_the_model_changes(self):
        switched = claude("m2", "r2", at=T2)
        switched["message"]["model"] = "claude-opus-4-1"
        same = claude("m2", "r2", at=T2)
        first = claude(context_window={"context_window_size": 1000000})
        changed = collect("claude", self.write("switch.jsonl", [first, switched]))["contexts"][0]
        self.assertIsNone(changed["window_tokens"], "no stale capacity from the previous model")
        kept = collect("claude", self.write("same.jsonl", [first, same]))["contexts"][0]
        self.assertEqual(kept["window_tokens"], 1000000)

    def test_copilot_old_assistant_usage(self):
        path = self.write("older.jsonl", [{"type": "assistant.usage", "timestamp": T1, "data": {
            "requestId": "r", "model": "gpt-5", "input_tokens": 50, "output_tokens": 5}}])
        record = collect("copilot", path)["usage"][0]
        self.assertEqual(record["input_tokens"], 50)
        self.assertIsNone(record["cache_read_tokens"])

    def test_invalid_numeric_and_unsafe_names_are_not_exported(self):
        row = native(usage={"input_tokens": -1, "output_tokens": True,
                            "cached_input_tokens": "123"})
        path = self.write("invalid.jsonl", [meta(), turn(model="https://invalid.example/" + CANARY), row])
        data = collect("codex", path)
        self.assertEqual(data["usage"][0]["model"], "unknown")
        for k in ("input_tokens", "output_tokens", "cache_read_tokens"):
            self.assertIsNone(data["usage"][0][k])
        self.assertNotIn(CANARY, json.dumps(data))

    def test_codex_native_item_wrapper_and_turn_pricing_dimensions(self):
        record = native()
        record["type"] = "response_item"
        record["payload"]["type"] = "token_usage_record"
        path = self.write("wrapped.jsonl", [meta(), turn(speed="fast", service_tier="priority",
            inference_geo="eu"), record])
        row = collect("codex", path)["usage"][0]
        self.assertEqual((row["speed"], row["service_tier"], row["inference_geo"]),
                         ("fast", "priority", "eu"))

    def test_claude_partial_streaming_does_not_shrink_context(self):
        path = self.write("partial-stream.jsonl", [claude(inp=50), claude(inp=10)])
        data = collect("claude", path)
        self.assertEqual(data["usage"][0]["input_tokens"], 120)
        self.assertEqual(data["contexts"][0]["used_tokens"], 120)

    def test_grok_newer_usage_does_not_hide_native_context_signal(self):
        self.json("sessions/g1/usage.json", {"sessionId": "g1", "updatedAt": T3, "turns": []})
        self.json("sessions/g1/signals.json", {"sessionId": "g1", "updatedAt": T1,
            "contextTokensUsed": 75, "contextWindowTokens": 1000})
        data = collect("grok", self.root)
        self.assertEqual(data["contexts"][0]["used_tokens"], 75)
        self.assertEqual(data["contexts"][0]["observed_at"], "2026-10-17T10:01:00.000Z")

    def test_reasoning_is_only_exported_as_valid_output_subset(self):
        path = self.write("reasoning.jsonl", [meta(), turn(), native(usage=cx_counts(100, 5, reasoning=7))])
        row = collect("codex", path)["usage"][0]
        self.assertIsNone(row["reasoning_tokens"])
        self.assertEqual(row["output_tokens"], 5)

    def test_codex_session_filter_uses_metadata_for_renamed_file(self):
        self.write("sessions/renamed.jsonl", [meta(), turn(), native()])
        self.assertEqual(len(collect("codex", self.root, session="child")["usage"]), 1)
        self.assertEqual(collect("codex", self.root, session="other")["usage"], [])


    # ------------------------------------------------------------ PR #40 review regressions

    def test_claude_thinking_server_tools_and_non_text_blocks(self):
        # Review 1.3: thinking text is counted as reasoning; blocks without text are counted, not sized.
        content = [{"type": "thinking", "thinking": "WEIGH OPTIONS", "signature": "s" * 50},
                   {"type": "redacted_thinking", "data": "z" * 40},
                   {"type": "server_tool_use", "id": "srv1", "name": "web_search", "input": {"query": "ab"}},
                   {"type": "web_search_tool_result", "tool_use_id": "srv1",
                    "content": [{"type": "web_search_result", "url": "u", "encrypted_content": "e" * 30}]},
                   {"type": "text", "text": "ANSWER"}]
        reply = claude(rid="q1", requestRef="R1")
        reply["message"]["content"] = content
        image = [{"type": "text", "text": "look"}, {"type": "image", "source": {"type": "base64", "data": "AAAA"}}]
        rows = [{"type": "api-request-shape", "sessionId": "c1", "shapeHash": "S", "shape": {"system": [], "tools": []}},
                {"type": "user", "sessionId": "c1", "timestamp": T0, "uuid": "u1", "message": {"role": "user", "content": image}},
                api_request("R1", [api_hash("user", image)]), reply,
                {"type": "user", "sessionId": "c1", "timestamp": T2, "uuid": "u2", "message": {"role": "user", "content": "next"}},
                api_request("R2", [api_hash("assistant", content), api_hash("user", [{"type": "text", "text": "next"}])],
                            base="R1", keep=1),
                claude("m2", "q2", at=T3, requestRef="R2")]
        ctx = collect("claude", self.write("thinking.jsonl", rows))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(ctx["composition_source"], "request_log")
        self.assertEqual(chars["reasoning"], len("WEIGH OPTIONS"))
        self.assertEqual(chars["tool_arguments"], len('{"query":"ab"}'))
        self.assertEqual(chars["assistant_messages"], len("ANSWER"))
        self.assertEqual(chars["user_messages"], len("look") + len("next"))
        self.assertEqual(ctx["non_text_blocks"], 3, "image, redacted thinking and an encrypted search result")
        visible = collect("claude", self.write("thinking-visible.jsonl", [r for r in rows if r["type"] != "api-request"]))
        self.assertEqual({c["name"]: c["characters"] for c in visible["contexts"][0]["categories"]}["reasoning"],
                         len("WEIGH OPTIONS"), "the visible-row estimate counts thinking text too")

    def test_claude_request_log_version_drift_degrades_without_crashing(self):
        # Review 1.4: string system prompt, integer IDs, float arguments, a final chunk without requestRef.
        args = {"timeout": 1.0, "path": "/tmp/x"}
        first = claude(rid="q1", requestRef=1)
        first["message"]["content"] = [{"type": "tool_use", "id": "t1", "name": "Bash", "input": args}]
        chunk = claude(rid="q1", requestRef=1, uuid="b2")
        chunk["message"]["content"] = [{"type": "text", "text": "done"}]
        result = [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]
        reply = json.loads(json.dumps(first["message"]["content"]).replace("1.0", "1")) + chunk["message"]["content"]
        rows = [{"type": "api-request-shape", "sessionId": "c1", "shapeHash": "S", "shape": {"system": "PLAIN SYSTEM", "tools": []}},
                user_row("go", "u1"), api_request(1, [api_hash("user", [{"type": "text", "text": "go"}])]),
                dict(first, uuid="b1"),
                # An auxiliary request is logged while the response is still streaming.
                api_request(99, []),
                chunk, {"type": "user", "sessionId": "c1", "timestamp": T2, "uuid": "u2",
                        "message": {"role": "user", "content": result}},
                api_request(2, [api_hash("assistant", reply), api_hash("user", result)], base=1, keep=1),
                claude("m2", "q2", at=T3, requestRef=2), claude("m2", "q2", at=T3, uuid="last")]
        ctx = collect("claude", self.write("drift.jsonl", rows))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(ctx["composition_source"], "request_log", "every message resolves")
        self.assertEqual(chars["system_prompt"], len("PLAIN SYSTEM"))
        self.assertEqual(chars["tool_results"], len("ok"))
        broken = rows[:1] + [{"type": "api-request", "sessionId": "c1", "id": "x", "tail": 5}] + rows[1:]
        data = collect("claude", self.write("broken.jsonl", broken))
        self.assertNotIn("composition_source", data["contexts"][0], "the visible-row estimate is kept")
        self.assertIn("request_log_unsupported", self.codes(data))

    def test_claude_partial_fallback_uses_the_inventory_at_the_measured_request(self):
        # PR-Agent "Unanchored Fallback": rows written after the anchored request never enter its estimate.
        rows = [user_row("hello", "u1"), api_request("R1", ["f" * 64]), claude(rid="q1", requestRef="R1"),
                user_row("written after the measured request " * 20, "u2")]
        ctx = collect("claude", self.write("anchored.jsonl", rows))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(ctx["composition_source"], "request_log_partial")
        self.assertEqual(chars["user_messages"], len("hello"))

    def test_claude_missing_shape_is_partial_and_named(self):
        # PR-Agent "Missing Shape": every message resolves, but the system prompt and tools were never logged.
        from usage_accounting import build_report, load_rates
        from usage_render import render_markdown
        rows = [user_row("hello", "u1"), api_request("R1", [api_hash("user", [{"type": "text", "text": "hello"}])], shape="absent"),
                claude(rid="q1", requestRef="R1")]
        data = collect("claude", self.write("noshape.jsonl", rows))
        ctx = data["contexts"][0]
        self.assertEqual((ctx["composition_source"], ctx["shape_recorded"], ctx["request_log_unresolved_messages"]),
                         ("request_log_partial", False, 0))
        self.assertIn("the request shape was not recorded", render_markdown(build_report(data, load_rates())))

    def test_claude_invalid_request_links_fall_back_to_the_transcript(self):
        # PR-Agent "Invalid Request": a dict base, a string tail or a boolean id is not guessed at.
        for bad in ({"base": {"id": "R0"}}, {"tail": "abc"}, {"id": True}, {"keep": "2"}):
            row = dict(api_request("R1", [api_hash("user", [{"type": "text", "text": "hello"}])]), **bad)
            data = collect("claude", self.write("invalid.jsonl", [user_row("hello", "u1"), row, claude(rid="q1", requestRef="R1")]))
            self.assertNotIn("composition_source", data["contexts"][0], bad)
            self.assertIn("request_log_unsupported", self.codes(data), bad)

    def test_claude_missing_base_messages_count_as_unresolved(self):
        rows = [user_row("hello", "u1"), api_request("R1", [api_hash("user", [{"type": "text", "text": "hello"}])]),
                api_request("R2", [], base="R1", keep=3), claude(rid="q1", requestRef="R2")]
        ctx = collect("claude", self.write("keep.jsonl", rows))["contexts"][0]
        self.assertEqual((ctx["composition_source"], ctx["request_log_unresolved_messages"]), ("request_log_partial", 2))

    def test_claude_compaction_summary_flag_and_retention(self):
        # Review 1.4.6 and 1.11: the structured flag marks the summary; retention is unknown until it is recorded.
        boundary = {"type": "system", "sessionId": "c1", "timestamp": T2, "subtype": "compact_boundary"}
        ctx = collect("claude", self.write("bound.jsonl", [claude(), boundary]))["contexts"][0]
        self.assertEqual(ctx["retention_status"], "unknown-after-compaction")
        summary = {"type": "user", "sessionId": "c1", "timestamp": T2, "uuid": "u9", "isCompactSummary": True,
                   "message": {"role": "user", "content": "Summary in another wording"}}
        rows = [claude(), boundary, summary, api_request("R1", [api_hash("user", [{"type": "text", "text": "Summary in another wording"}])]),
                claude("m2", "q2", at=T3, requestRef="R1")]
        ctx = collect("claude", self.write("summary.jsonl", rows))["contexts"][0]
        self.assertEqual(ctx["retention_status"], "recorded-visible-history")
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(chars["compaction_summary"], len("Summary in another wording"))
        self.assertNotIn("user_messages", chars)

    def test_claude_loaded_skill_text_is_sized_per_skill(self):
        # Review 3.2: a skill body injected as a user row or a system blob is a loaded skill, sized by name.
        body = "Base directory for this skill: /home/u/.claude/skills/write-prd\n\n# PRD\n\nsteps"
        system = [{"type": "text", "text": "### Skill: deploy\n\nBase directory for this skill: /s/deploy\n\nbody"}]
        rows = [user_row(body, "u1"), api_request("R1", [api_hash("user", [{"type": "text", "text": body}]),
                                                         api_hash("system", system)]),
                blob("system", system), claude(rid="q1", requestRef="R1")]
        ctx = collect("claude", self.write("skills.jsonl", rows))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(chars["loaded_skills"], len(body) + len(system[0]["text"]))
        self.assertNotIn("user_messages", chars)
        sizes = {s["name"]: s["characters"] for s in ctx["loaded_skill_sizes"]}
        self.assertEqual(sizes, {"write-prd": len(body), "deploy": len(system[0]["text"])})

    # ------------------------------------------------------------ PR-Agent review of ce95023

    def test_claude_partial_fallback_excludes_the_anchored_response(self):
        # PR-Agent "Response Leakage": the reply a request generated is never input to that request.
        reply = "LONG REPLY " * 50
        first = claude("m2", "q1", requestRef="R1", at=T2, uuid="c1")
        first["message"]["content"] = [{"type": "text", "text": reply}]
        second = claude("m2", "q1", requestRef="R1", at=T2, uuid="c2")
        second["message"]["content"] = [{"type": "thinking", "thinking": "WEIGH " * 30}]
        rows = [user_row("hello", "u1"), claude(rid="q0", uuid="a1"), user_row("again", "u2"),
                api_request("R1", ["f" * 64]), first, second]
        ctx = collect("claude", self.write("leak.jsonl", rows))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(ctx["composition_source"], "request_log_partial")
        self.assertEqual(chars["assistant_messages"], len(CANARY), "the earlier reply counts, the anchored one does not")
        self.assertEqual(chars["user_messages"], len("hello") + len("again"))
        self.assertNotIn("reasoning", chars)

    def test_claude_huge_keep_is_a_missing_span_not_a_list(self):
        # PR-Agent "Unbounded Padding": a corrupt keep never allocates one entry per missing message.
        from usage_collectors import ClaudeRequestLog
        log = ClaudeRequestLog()
        log.request(api_request("R1", ["a" * 64]))
        log.request(api_request("R2", ["b" * 64], base="R1", keep=10 ** 15))
        log.request(api_request("R3", ["c" * 64], base="R2", keep=3))
        self.assertEqual(log.hashes("R2"), ["a" * 64, 10 ** 15 - 1, "b" * 64])
        self.assertEqual(log.hashes("R3"), ["a" * 64, 2, "c" * 64], "a kept prefix cuts through the span")
        rows = [user_row("hello", "u1"), api_request("R1", [api_hash("user", [{"type": "text", "text": "hello"}])]),
                api_request("R2", [], base="R1", keep=10 ** 15), claude(rid="q1", requestRef="R2")]
        ctx = collect("claude", self.write("huge-keep.jsonl", rows))["contexts"][0]
        self.assertEqual((ctx["composition_source"], ctx["request_log_messages"], ctx["request_log_unresolved_messages"]),
                         ("request_log_partial", 10 ** 15, 10 ** 15 - 1))

    def test_claude_compact_summary_flag_outranks_a_blob_in_either_order(self):
        # PR-Agent "Summary Overwrite": the text does not start with the known summary preamble.
        text = "Summary in another wording"
        summary = {"type": "user", "sessionId": "c1", "timestamp": T2, "uuid": "u9", "isCompactSummary": True,
                   "message": {"role": "user", "content": text}}
        block = [{"type": "text", "text": text}]
        request = api_request("R1", [api_hash("user", block)])
        for name, rows in (("summary-first", [summary, request, blob("user", block)]),
                           ("blob-first", [request, blob("user", block), summary])):
            ctx = collect("claude", self.write(name + ".jsonl", rows + [claude("m2", "q2", at=T3, requestRef="R1")]))["contexts"][0]
            chars = {c["name"]: c["characters"] for c in ctx["categories"]}
            self.assertEqual(ctx["request_log_unresolved_messages"], 0, name)
            self.assertEqual(chars["compaction_summary"], len(text), name)
            self.assertNotIn("user_messages", chars, name)

    def test_canonical_json_writes_numbers_as_javascript_does(self):
        # PR-Agent "Hash Mismatch": expected strings are node's JSON.stringify output.
        from usage_collectors import canonical_json, js_number
        cases = {1e-05: "0.00001", 1e-07: "1e-7", 1e21: "1e+21", 1e20: "100000000000000000000", 1.0: "1",
                 -0.0: "0", 1.5e300: "1.5e+300", 2 ** 53 + 1: "9007199254740992",
                 12345678901234567890: "12345678901234567000", 123.456: "123.456", 5e-324: "5e-324",
                 0.000001: "0.000001", -2.5e-07: "-2.5e-7", 0.1 + 0.2: "0.30000000000000004", 7: "7"}
        for value, expected in cases.items():
            self.assertEqual(js_number(value), expected, repr(value))
        self.assertEqual(canonical_json({"b": [1e-05, True, None], "a": "Zażółć"}),
                         '{"a":"Zażółć","b":[0.00001,true,null]}')
        args = {"ratio": 0.00001, "big": 1e21}
        use = claude(rid="q1", requestRef="R1")
        use["message"]["content"] = [{"type": "tool_use", "id": "t1", "name": "Bash", "input": args}]
        result = [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]
        js_hash = sha256('{"content":[{"id":"t1","input":{"big":1e+21,"ratio":0.00001},"name":"Bash","type":"tool_use"}],'
                         '"role":"assistant"}'.encode()).hexdigest()
        rows = [user_row("go", "u1"), api_request("R1", [api_hash("user", [{"type": "text", "text": "go"}])]), use,
                {"type": "user", "sessionId": "c1", "timestamp": T2, "uuid": "u2", "message": {"role": "user", "content": result}},
                api_request("R2", [js_hash, api_hash("user", result)], base="R1", keep=1),
                claude("m2", "q2", at=T3, requestRef="R2")]
        ctx = collect("claude", self.write("js-numbers.jsonl", rows))["contexts"][0]
        self.assertEqual((ctx["composition_source"], ctx["request_log_unresolved_messages"]), ("request_log_partial", 0),
                         "every message resolves; only the shape is absent")

    def test_claude_invalid_shape_row_is_not_recorded(self):
        # PR-Agent "Invalid Shape": a shape row without its object, system prompt or tool list is partial.
        hello = api_hash("user", [{"type": "text", "text": "hello"}])
        valid = {"type": "api-request-shape", "sessionId": "c1", "shapeHash": "S", "shape": {"system": "SYS", "tools": []}}
        for bad in (None, "text", [], {"tools": []}, {"system": "SYS", "tools": "x"}):
            invalid = {"type": "api-request-shape", "sessionId": "c1", "shapeHash": "S", "shape": bad}
            rows = [invalid, user_row("hello", "u1"), api_request("R1", [hello]), claude(rid="q1", requestRef="R1")]
            ctx = collect("claude", self.write("bad-shape.jsonl", rows))["contexts"][0]
            self.assertEqual((ctx["composition_source"], ctx["shape_recorded"]), ("request_log_partial", False), bad)
            rows = [valid] + rows
            ctx = collect("claude", self.write("bad-shape-again.jsonl", rows))["contexts"][0]
            self.assertEqual((ctx["composition_source"], ctx["shape_recorded"]), ("request_log", True),
                             "an invalid copy never replaces a recorded shape")

    def test_titles_redact_json_style_assignments(self):
        # PR-Agent "Quoted Secrets".
        from usage_common import clean_title, safe_name
        self.assertEqual(clean_title('Set "password": "value" now'), "Set [redacted] now")
        self.assertEqual(clean_title("Use 'api_key': 'a b c d' here"), "Use [redacted] here")
        self.assertEqual(clean_title('Config {"token":"abc"} done'), "Config {[redacted] done")
        self.assertEqual(clean_title("Fix password: reset flow"), "Fix password: reset flow", "short unquoted text stays")
        self.assertEqual(safe_name('"secret":"x"'), "unknown")

    def test_chars_per_token_matches_model_versions(self):
        # PR-Agent "Wrong Token Ratio": 3.1 for Claude 4.7+ and 5.x only.
        from usage_common import chars_per_token
        dense = ("claude-opus-4-7", "claude-opus-4-7[1m]", "claude-opus-4-8-20260101", "claude-opus-5-5",
                 "claude-opus-5-5[1m]", "claude-sonnet-5", "us.anthropic.claude-opus-4-7-v1:0")
        plain = ("claude-sonnet-4-5", "claude-sonnet-4-5-20250929", "claude-haiku-4-5-20251001", "claude-opus-4-1",
                 "claude-sonnet-4-20250514", "claude-3-5-sonnet-20241022", "claude-3-7-sonnet-20250219",
                 "claude-sonnet-4-5[1m]", "gpt-5", None)
        for model in dense:
            self.assertEqual(chars_per_token(model), 3.1, model)
        for model in plain:
            self.assertEqual(chars_per_token(model), 4.0, model)

    def test_old_layout_sidechain_file_is_a_subagent(self):
        # Review 1.4.8: an agent-*.jsonl beside the parent keeps the parent's sessionId in every row.
        row = claude(mid="s", rid="s", isSidechain=True)
        data = collect("claude", self.write("projects/p/agent-abc.jsonl", [row]))
        self.assertEqual((data["sessions"][0]["session_id"], data["sessions"][0]["parent_session_id"]), ("agent-abc", "c1"))

    def test_non_ascii_tool_arguments_are_measured_as_sent(self):
        # Review 1.6: compact UTF-8 JSON, not ASCII escapes.
        args = {"prompt": "Zażółć gęślą jaźń"}
        use = claude()
        use["message"]["content"] = [{"type": "tool_use", "id": "t1", "name": "Agent", "input": args}]
        data = collect("claude", self.write("utf8.jsonl", [use]))
        chars = {c["name"]: c["characters"] for c in data["contexts"][0]["categories"]}
        expected = len(json.dumps(args, ensure_ascii=False, separators=(",", ":")))
        self.assertEqual(chars["tool_arguments"], expected)
        self.assertEqual(data["tools"][0]["argument_chars"], expected)

    def test_titles_redact_credentials_and_keep_one_precedence_rule(self):
        # Review 1.5 and 1.10.
        from usage_common import clean_title, prefer_title, safe_name
        for secret in ("sk-ant-api03-abcdefghijkl1234", "ghp_1234567890abcdef1234567890abcdef",
                       "github_pat_11ABCDEFG0123456789_abcdefghij", "AKIAIOSFODNN7EXAMPLE",
                       "xoxb-1234567890-abcdef", "Bearer abcdef1234567890xyz"):
            title = clean_title(f"Debug {secret} now")
            self.assertEqual(title, "Debug [redacted] now", secret)
            if " " not in secret:
                self.assertEqual(safe_name(secret), "unknown", secret)
        self.assertIsNone(clean_title("sk-proj-abcdefghijklmnop"))
        self.assertEqual(clean_title("Fix bearer token refresh"), "Fix bearer token refresh")
        ai_late = {"title": "Generated", "title_source": "ai", "end": "2026-10-02T00:00:00.000Z"}
        custom_early = {"title": "Mine", "title_source": "custom", "end": "2026-10-01T00:00:00.000Z"}
        self.assertTrue(prefer_title(ai_late, custom_early), "a rename outranks a later generated title")
        self.assertFalse(prefer_title(custom_early, ai_late))
        self.write("projects/p/c1.jsonl", [{"type": "ai-title", "sessionId": "c1", "aiTitle": "Generated"}, claude()])
        self.write("projects/p/copy/c1.jsonl", [{"type": "custom-title", "sessionId": "c1", "customTitle": "Mine"},
                                               claude(mid="m0", rid="q0", at=T0)])
        session = collect("claude", self.root)["sessions"][0]
        self.assertEqual((session["title"], session["title_source"]), ("Mine", "custom"))

    def test_codex_thread_name_compares_update_times(self):
        self.write("sessions/2026/10/17/rollout-child.jsonl", [meta(), turn(), native()])
        self.write("session_index.jsonl", [
            {"id": "child", "thread_name": "Earlier", "updated_at": "2026-10-17T11:30:00+02:00"},
            {"id": "child", "thread_name": "Later", "updated_at": "2026-10-17T10:00:00Z"}])
        self.assertEqual(collect("codex", self.root)["sessions"][0]["title"], "Later", "09:30Z is before 10:00Z")


    # ------------------------------------------------------------ PR-Agent review of 09352fe

    def test_titles_redact_url_userinfo(self):
        from usage_common import clean_title
        self.assertEqual(clean_title("Fix postgres://app:hunter2@db.local/main import"),
                         "Fix postgres://[redacted]@db.local/main import")
        self.assertEqual(clean_title("Open https://example.com/a@b"), "Open https://example.com/a@b")

    def test_claude_blob_without_a_usable_message_stays_unresolved(self):
        hello = [{"type": "text", "text": "hello"}]
        missing = api_hash("user", [{"type": "text", "text": "lost"}])
        for bad in (None, "text", {"role": "user"}, {"content": "x"}):
            rows = [user_row("hello", "u1"), api_request("R1", [api_hash("user", hello), missing]),
                    {"type": "api-request-blob", "sessionId": "c1", "hash": missing, "message": bad},
                    claude(rid="q1", requestRef="R1")]
            ctx = collect("claude", self.write("bad-blob.jsonl", rows))["contexts"][0]
            self.assertEqual((ctx["composition_source"], ctx["request_log_unresolved_messages"]),
                             ("request_log_partial", 1), bad)

    def test_claude_missing_base_keeps_the_resolved_tail(self):
        from usage_collectors import ClaudeRequestLog
        log = ClaudeRequestLog()
        log.request(api_request("R2", ["a" * 64], base="gone", keep=0))
        log.request(api_request("R3", ["b" * 64], base="gone", keep=2))
        log.request(api_request("R4", ["c" * 64], base="R3", keep=3))
        self.assertEqual(log.hashes("R2"), ["a" * 64], "keep 0 needs no base")
        self.assertEqual(log.hashes("R3"), [2, "b" * 64], "the missing base is an unresolved span")
        self.assertEqual(log.hashes("R4"), [2, "b" * 64, "c" * 64])
        self.assertIsNone(log.hashes("unknown"))
        rows = self.request_log_rows()
        rows[6] = api_request("R2", rows[6]["tail"], base="gone", keep=0)
        ctx = collect("claude", self.write("no-base.jsonl", rows))["contexts"][0]
        self.assertEqual((ctx["composition_source"], ctx["request_log_messages"]), ("request_log", 3))

    def test_claude_lone_surrogate_hashes_as_javascript_does(self):
        # Hashes from node: JSON.stringify writes a lone surrogate as a lowercase escape.
        from usage_collectors import canonical_json
        self.assertEqual(canonical_json({"role": "user", "content": [{"type": "text", "text": "cut \ud83d"}]}),
                         '{"content":[{"text":"cut \\ud83d","type":"text"}],"role":"user"}')
        prompt = "ffda5e2881e1fbc6a67031e78a82dae66f45dd77a3dcf436cfbbd6dc8119e6d3"
        result = "59647e15ad758152b99cfb9bd4a63a442f78095159371472c2eb567a6c65870c"
        rows = [{"type": "user", "sessionId": "c1", "timestamp": T0, "uuid": "u1",
                 "message": {"role": "user", "content": [{"type": "text", "text": "cut \ud83d"}]}},
                api_request("R1", [prompt]), claude(rid="q0", uuid="a1"),
                {"type": "user", "sessionId": "c1", "timestamp": T1, "uuid": "u2", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": "read \ude00 end"}]}},
                api_request("R2", [api_hash("assistant", [{"type": "text", "text": CANARY}]), result], base="R1", keep=1),
                claude("m2", "q2", at=T2, requestRef="R2")]
        path = self.root / "surrogate.jsonl"
        path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="ascii")
        data = collect("claude", path)
        ctx = data["contexts"][0]
        self.assertNotIn("request_log_unsupported", self.codes(data))
        self.assertEqual((ctx["request_log_messages"], ctx["request_log_unresolved_messages"]), (3, 0))

    def test_claude_merged_user_rows_keep_the_compact_summary(self):
        text = "Summary in another wording"
        summary = {"type": "user", "sessionId": "c1", "timestamp": T2, "uuid": "u9", "isCompactSummary": True,
                   "message": {"role": "user", "content": text}}
        merged = [{"type": "text", "text": text}, {"type": "text", "text": "next"}]
        rows = [summary, user_row("next", "u10"), api_request("R1", [api_hash("user", merged)]),
                blob("user", merged), claude("m2", "q2", at=T3, requestRef="R1")]
        ctx = collect("claude", self.write("merged-summary.jsonl", rows))["contexts"][0]
        chars = {c["name"]: c["characters"] for c in ctx["categories"]}
        self.assertEqual(ctx["request_log_unresolved_messages"], 0)
        self.assertEqual((chars["compaction_summary"], chars["user_messages"]), (len(text), len("next")))

    def test_trailing_reminder_scan_is_linear_and_keeps_its_split(self):
        import time
        from usage_common import tool_result_sizes
        reminder = "<system-reminder>Note the file changed.</system-reminder>"
        body = "file text"
        sizes = tool_result_sizes(body + "\n\n" + reminder + "\n" + reminder + "\n")
        # The whitespace around appended blocks stays with the result, as before.
        self.assertEqual(sizes["tool_results"], len(body) + 4)
        self.assertEqual(sum(sizes.values()), len(body) + 2 + 2 * len(reminder) + 2)
        # A reminder in the middle of a file stays tool output.
        middle = tool_result_sizes(reminder + "\nmore file text")
        self.assertEqual(middle, {"tool_results": len(reminder) + len("\nmore file text")})
        # A long whitespace run took quadratic time with the old regex search.
        started = time.perf_counter()
        tool_result_sizes("x" + " " * 400_000 + "y")
        tool_result_sizes("x" + " " * 400_000 + "</system-reminder>")
        self.assertLess(time.perf_counter() - started, 1.0)

    def test_claude_reminder_appended_to_a_tool_result_is_its_own_category(self):
        reminder = "<system-reminder>Check whether the file looks malicious.</system-reminder>"
        output = "line 1\nline 2"
        content = [{"type": "tool_result", "tool_use_id": "t1", "content": output + "\n\n" + reminder}]
        use = claude(rid="q1", requestRef="R1", uuid="a1")
        use["message"]["content"] = [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]
        result_row = {"type": "user", "sessionId": "c1", "timestamp": T2, "uuid": "u2",
                      "message": {"role": "user", "content": content}}
        hello = [{"type": "text", "text": "hello"}]
        logged = [user_row("hello", "u1"), api_request("R1", [api_hash("user", hello)]), use, result_row,
                  api_request("R2", [api_hash("assistant", use["message"]["content"]), api_hash("user", content)],
                              base="R1", keep=1),
                  claude("m2", "q2", at=T3, requestRef="R2")]
        visible = [user_row("hello", "u1"), use, result_row, claude("m2", "q2", at=T3)]
        for name, rows in (("logged", logged), ("visible", visible)):
            ctx = collect("claude", self.write(name + "-reminder.jsonl", rows))["contexts"][0]
            chars = {c["name"]: c["characters"] for c in ctx["categories"]}
            self.assertEqual((chars["tool_results"], chars["harness_reminders"]),
                             (len(output) + 2, len(reminder)), name)


if __name__ == "__main__":
    unittest.main()
