"""The compact synthetic dataset the report tests count by hand (42 requests, three agents, one context).

It was the CLI demo before the demo grew a session hierarchy; the hand-counted totals in the tests depend on it.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "agent-usage-analytics" / "scripts"))
from usage_accounting import merge
from usage_common import context_observation, dataset, digest, timestamp


def sample_data() -> dict:
    data = dataset()
    base = datetime(2026, 10, 1, 9, tzinfo=timezone.utc)
    models = [("codex", "gpt-6.1-sol"), ("claude", "claude-opus-5-5"), ("copilot", "claude-sonnet-5-5")]
    for day in range(14):
        for index, (agent, model) in enumerate(models):
            sid = f"sample-{agent}-{day // 4}"
            when = timestamp((base + timedelta(days=day, hours=index)).isoformat())
            inp = 24000 + day * 1800 + index * 9000
            row = {"id": digest(agent, day), "agent": agent, "session_id": sid, "model": model,
                   "timestamp": when, "input_tokens": inp, "cache_read_tokens": inp // 2,
                   "cache_write_tokens": 1000, "cache_write_5m_tokens": 1000, "cache_write_1h_tokens": 0,
                   "output_tokens": 1500 + day * 90, "reasoning_tokens": 300, "request_count": 1,
                   "account": "sample", "device": "synthetic", "origin": "synthetic", "quality": "reported",
                   "source_id": "sample", "speed": "standard", "inference_geo": "global", "unit": "request"}
            data["usage"].append(row)
            data["sessions"].append({"id": digest("session", sid), "agent": agent, "session_id": sid,
                                     "start": when, "end": when, "device": "synthetic", "origin": "synthetic"})
            data["tools"].append({"id": digest("tool", agent, day), "agent": agent, "session_id": sid,
                                  "timestamp": when, "name": "read_file" if day % 3 else "search_docs", "kind": "tool",
                                  "argument_chars": 140, "result_chars": 6000 + day * 1100})
    data["contexts"].append(context_observation("codex", "sample-codex-3", "2026-10-14T11:00:00Z",
        {"system_prompt": 9000, "instructions": 16000, "skill_catalog": 7800, "loaded_skills": 12000,
         "tool_arguments": 9000, "tool_results": 59000, "subagent_reports": 6000, "harness_reminders": 3000,
         "user_messages": 10000, "assistant_messages": 28000}, 68000, 200000, 2, model="gpt-6.1-sol"))
    data["sources"].append({"id": "sample", "agent": "multiple", "origin": "synthetic", "device": "synthetic",
                             "contract": "synthetic", "files_seen": 3, "files_parsed": 3, "rows_seen": 42, "malformed_rows": 0})
    data["quotas"].append({"id": "sample-quota", "agent": "codex", "account": "sample", "bucket": "weekly",
        "window_minutes": 10080, "resets_at": "2026-10-20T09:00:00Z", "used_percent": 38,
        "observed_at": "2026-10-14T11:00:00Z", "origin": "synthetic"})
    return merge(data)
