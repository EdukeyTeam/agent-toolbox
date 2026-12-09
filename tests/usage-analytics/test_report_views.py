"""Session hierarchy, branch accounting, data-used, next prompts and report formats (ADR-002). Synthetic data only."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "agent-usage-analytics" / "scripts"))
from agent_usage import demo_data, main
from usage_accounting import build_report, load_rates, merge
from usage_collectors import collect
from usage_render import parse_formats, render_markdown, write_reports
from usage_store import Ledger, normalize_import
import test_collectors as fixtures
from test_collectors import T1, T2, claude, cx_counts, meta, snapshot, turn

PARENT = "11111111-1111-4111-8111-111111111111"
CHILD = "22222222-2222-4222-8222-222222222222"
FORK = "33333333-3333-4333-8333-333333333333"


def claude_row(mid, sid, inp=1000, at=T1, fork=None):
    row = claude(mid=mid, rid="req-" + mid, inp=inp, at=at, sessionId=sid, uuid="u-" + mid)
    if fork:
        row["forkedFrom"] = {"sessionId": fork, "messageUuid": "u-" + mid}
    return row


class Hierarchy(unittest.TestCase):
    setUp = fixtures.CollectorTests.setUp
    tearDown = fixtures.CollectorTests.tearDown
    write = fixtures.CollectorTests.write
    json = fixtures.CollectorTests.json

    def test_claude_subagent_meta_supplies_type_description_and_model(self):
        self.write("projects/p/main.jsonl", [claude_row("m1", "main")])
        self.write("projects/p/main/subagents/agent-a1.jsonl", [claude_row("s1", "main")])
        self.json("projects/p/main/subagents/agent-a1.meta.json", {
            "agentType": "Explore", "description": "Map the parcel loader api_key=abcd1234efgh5678 " + "x" * 300,
            "model": "claude-haiku-5-5", "toolUseId": "toolu_private", "spawnDepth": 1, "requestShape": "PRIVATE"})
        data = collect("claude", self.root)
        sub = next(s for s in data["sessions"] if s["session_id"] == "agent-a1")
        self.assertEqual((sub["role"], sub["parent_session_id"], sub["agent_type"], sub["subagent_model"]),
                         ("subagent", "main", "Explore", "claude-haiku-5-5"))
        self.assertTrue(sub["description"].startswith("Map the parcel loader [redacted]"), sub["description"])
        self.assertLessEqual(len(sub["description"]), 120)
        self.assertNotIn("toolu_private", json.dumps(data))
        self.assertNotIn("PRIVATE", json.dumps(data))
        main_row = next(s for s in data["sessions"] if s["session_id"] == "main")
        self.assertEqual((main_row["role"], main_row["parent_session_id"]), ("main", None))
        report = build_report(data, load_rates())
        entry = next(s for s in report["sessions"] if s["session_id"] == "agent-a1")
        self.assertEqual((entry["role"], entry["agent_type"]), ("subagent", "Explore"))
        shared = build_report(data, load_rates(), share=True)
        entry = next(s for s in shared["sessions"] if s["role"] == "subagent")
        self.assertIsNone(entry["description"], "free-text descriptions are hidden in share mode")
        self.assertEqual(entry["agent_type"], "Explore", "built-in agent types stay readable")
        self.assertNotIn("parcel loader", json.dumps(shared))

    def test_claude_branch_copies_count_once_in_the_ancestor(self):
        # Before ADR-002 the copied rows counted in a branch-only report, and in a full collection they could be
        # attributed to the branch when its file sorted first.
        self.write("projects/p/z-ancestor.jsonl", [claude_row("m1", "anc"), claude_row("m2", "anc", at=T2)])
        self.write("projects/p/a-branch.jsonl", [claude_row("m1", "br", fork="anc"), claude_row("m2", "br", at=T2, fork="anc"),
                                                 claude_row("m3", "br", inp=500, at=T2)])
        only = collect("claude", self.root / "projects/p/a-branch.jsonl")
        self.assertEqual([r["input_tokens"] for r in only["usage"]], [570], "only the branch's own request")
        branch = only["sessions"][0]
        self.assertEqual((branch["role"], branch["ancestor_session_id"], branch["parent_session_id"],
                          branch["inherited_requests_excluded"]), ("branch", "anc", None, 2))
        full = collect("claude", self.root)
        owners = sorted((r["session_id"], r["input_tokens"]) for r in full["usage"])
        self.assertEqual(owners, [("anc", 1070), ("anc", 1070), ("br", 570)])
        report = build_report(merge(only, full), load_rates())
        self.assertEqual(report["summary"]["requests"], 3)
        row = next(s for s in report["sessions"] if s["session_id"] == "br")
        self.assertEqual((row["role"], row["ancestor_session_id"]), ("branch", "anc"))
        excluded = {e["reason"]: e["count"] for e in report["data_used"]["excluded"]}
        self.assertEqual(excluded["Requests a branch copied from its ancestor session (counted once, in the ancestor)"], 2)
        alone = build_report(only, load_rates(), session_id="br")
        self.assertIn("branched from another session", alone["data_used"]["scope_text"])
        self.assertTrue(any("ancestor session that is not in this report" in g for g in alone["data_used"]["known_gaps"]))

    def test_codex_spawn_is_a_subagent_and_plain_fork_is_a_branch(self):
        spawn = {"subagent": {"thread_spawn": {"parent_thread_id": PARENT, "depth": 1, "agent_nickname": "Euler",
                                               "agent_role": "explorer"}}}
        self.write(f".codex/sessions/rollout-{PARENT}.jsonl", [meta(PARENT), turn(), snapshot(cx_counts(100))])
        self.write(f".codex/sessions/rollout-{CHILD}.jsonl", [meta(CHILD, source=spawn), turn(), snapshot(cx_counts(40))])
        self.write(f".codex/sessions/rollout-{FORK}.jsonl", [meta(FORK, forked_from_id=PARENT), turn(), snapshot(cx_counts(70))])
        data = collect("codex", self.root / ".codex")
        sessions = {s["session_id"]: s for s in data["sessions"]}
        self.assertEqual((sessions[CHILD]["role"], sessions[CHILD]["parent_session_id"], sessions[CHILD]["description"],
                          sessions[CHILD]["agent_type"]), ("subagent", PARENT, "Euler", "explorer"))
        self.assertEqual((sessions[FORK]["role"], sessions[FORK]["parent_session_id"], sessions[FORK]["ancestor_session_id"]),
                         ("branch", None, PARENT))
        self.assertEqual(sessions[PARENT]["role"], "main")
        selected = collect("codex", self.root / ".codex", session=PARENT)
        self.assertEqual({s["session_id"] for s in selected["sessions"]}, {PARENT, CHILD}, "a branch is not collected with its ancestor")
        review = self.write("review.jsonl", [meta("rev", source={"subagent": "review"}, forked_from_id=PARENT), turn(),
                                             snapshot(cx_counts(10))])
        session = collect("codex", review)["sessions"][0]
        self.assertEqual((session["role"], session["parent_session_id"], session["agent_type"]), ("subagent", PARENT, "review"))

    def test_hierarchy_survives_import_and_the_ledger(self):
        self.write("projects/p/main.jsonl", [claude_row("m1", "main")])
        self.write("projects/p/main/subagents/agent-a1.jsonl", [claude_row("s1", "main")])
        self.json("projects/p/main/subagents/agent-a1.meta.json", {"agentType": "Plan", "description": "Plan the import"})
        self.write("projects/p/branch.jsonl", [claude_row("m1", "branch", fork="main"), claude_row("b1", "branch")])
        ledger = Ledger(self.root / "history.sqlite")
        try:
            ledger.add(collect("claude", self.root))
            stored = ledger.read()
        finally:
            ledger.close()
        sessions = {s["session_id"]: s for s in stored["sessions"]}
        self.assertEqual((sessions["agent-a1"]["role"], sessions["agent-a1"]["description"]), ("subagent", "Plan the import"))
        self.assertEqual((sessions["branch"]["role"], sessions["branch"]["ancestor_session_id"],
                          sessions["branch"]["inherited_requests_excluded"]), ("branch", "main", 1))
        report = build_report(stored, load_rates())
        branch = next(s for s in report["sessions"] if s["session_id"] == "branch")
        self.assertEqual(branch["requests"], 1)
        bad = normalize_import({"schema_version": 1, "sessions": [{"agent": "claude", "session_id": "x", "role": "<b>boss</b>"}]})
        self.assertIsNone(bad["sessions"][0]["role"])

    def test_old_session_records_without_hierarchy_still_report(self):
        data = normalize_import({"schema_version": 1, "usage": [
            {"agent": "claude", "session_id": "s1", "input_tokens": 10, "output_tokens": 2, "timestamp": T1},
            {"agent": "claude", "session_id": "s2", "parent_session_id": "s1", "input_tokens": 5, "output_tokens": 1, "timestamp": T1}]})
        report = build_report(data, load_rates())
        roles = {s["session_id"]: s["role"] for s in report["sessions"]}
        self.assertEqual(roles, {"s1": "main", "s2": "subagent"}, "a usage row's parent still marks a subagent")


class DataUsedAndPrompts(unittest.TestCase):
    def test_usage_report_scope_counts_and_gaps(self):
        report = build_report(demo_data(), load_rates(), since="2026-11-02", until="2026-11-09", command="usage",
                              source_roots=[{"agent": "claude", "path": "/example/.claude"}])
        used = report["data_used"]
        self.assertEqual(used["scope_text"], "All Codex and Claude Code sessions, 2026-11-02 to 2026-11-08")
        self.assertEqual(used["command"], "usage")
        self.assertEqual(used["agents"], ["codex", "claude"])
        self.assertEqual(used["sessions_included"], {"main": 5, "subagent": 3, "branch": 1})
        self.assertEqual((used["files_seen"], used["files_parsed"], used["rows_seen"], used["malformed_rows"]), (9, 9, 2760, 1))
        self.assertEqual(used["source_roots"], [{"agent": "claude", "path": "/example/.claude"}])
        self.assertIn({"reason": "Malformed or partial lines", "count": 1}, used["excluded"])
        self.assertTrue(used["known_gaps"][0].startswith("Other devices, cloud or web runs"))
        prompts = report["next_prompts"]
        self.assertTrue(3 <= len(prompts) <= 5)
        self.assertIn("Compare with the previous month", prompts)
        self.assertTrue(all(isinstance(p, str) and p for p in prompts))

    def test_usage_scope_names_only_agents_with_usage_in_the_period(self):
        data = demo_data()
        data["usage"] = [r for r in data["usage"] if r.get("agent") == "claude"]
        report = build_report(data, load_rates(), command="usage")
        used = report["data_used"]
        self.assertTrue(used["scope_text"].startswith("All Claude Code sessions"), used["scope_text"])
        self.assertIn("Codex sources were read but have no usage in this period.", used["known_gaps"])

    def test_session_report_scope_and_prompts(self):
        sid = "5f1c2a90-7e4b-4c1d-9a51-2b7c0e9d1a01"
        report = build_report(demo_data(), load_rates(), session_id=sid, command="session")
        self.assertEqual(report["data_used"]["scope_text"], "One Claude Code session and its 3 subagents")
        self.assertEqual(report["data_used"]["sessions_included"], {"main": 1, "subagent": 3, "branch": 0})
        self.assertIn("Other sessions in the same period are not included. Ask for a period report to compare.",
                      report["data_used"]["known_gaps"])
        self.assertEqual({s["role"] for s in report["sessions"]}, {"main", "subagent"}, "the branch of this session is not added")
        self.assertIn("Which subagent in this session cost the most, and why?", report["next_prompts"])
        self.assertIn("Show this month's usage across all my agents", report["next_prompts"])
        markdown = render_markdown(report)
        self.assertIn("## Session tree", markdown)
        self.assertIn("Subagent: Map the export modules and their callers", markdown)
        self.assertIn("| TOTAL |", markdown)
        self.assertIn("## Data used", markdown)
        self.assertIn("## Ask next", markdown)

    def test_share_mode_hides_titles_descriptions_roots_and_prompt_ids(self):
        sid = "5f1c2a90-7e4b-4c1d-9a51-2b7c0e9d1a01"
        for session in (None, sid):
            report = build_report(demo_data(), load_rates(), session_id=session, share=True,
                                  source_roots=[{"agent": "claude", "path": "/example/private/.claude"}])
            text = json.dumps(report)
            for secret in ("Refactor the billing export pipeline", "Map the export modules", "/example/private", sid, sid[:8]):
                self.assertNotIn(secret, text, secret)
            self.assertIsNone(report["data_used"]["source_roots"])
            self.assertNotIn("Make a share version of this report for a course", report["next_prompts"])
            self.assertTrue(all(s.get("ancestor_title") is None for s in report["sessions"]))
            branch = [s for s in report["sessions"] if s["role"] == "branch"]
            for row in branch:
                self.assertTrue(row["ancestor_session_id"].startswith("item-"))
            # The fixed "unclassified" task label identifies nothing, so the dashboard can still tell it apart.
            self.assertIn("unclassified", [t["label"] for t in report["tasks"]])


class FormatsAndDemo(unittest.TestCase):
    def run_main(self, *args):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = main(list(args))
        return code, (json.loads(stdout.getvalue()) if stdout.getvalue() else None)

    def test_format_choices_always_include_json(self):
        self.assertEqual(parse_formats(None), ("html", "json"))
        self.assertEqual(parse_formats("md"), ("json", "markdown"))
        self.assertEqual(parse_formats("docx,html"), ("html", "json", "docx"))
        self.assertEqual(parse_formats("all"), ("html", "json", "markdown", "docx"))
        with self.assertRaises(ValueError):
            parse_formats("pdf")
        with tempfile.TemporaryDirectory() as temp:
            for value, expected in ((None, {"html", "json"}), ("md", {"json", "markdown"}), ("json", {"json"}),
                                    ("all", {"html", "json", "markdown", "docx"})):
                out = Path(temp) / str(value)
                args = ["demo", "--out", str(out)] + (["--format", value] if value else [])
                code, result = self.run_main(*args)
                self.assertEqual(code, 0)
                self.assertEqual(set(result["artifacts"]), expected, value)
                self.assertEqual({p.suffix for p in out.iterdir()},
                                 {{"html": ".html", "json": ".json", "markdown": ".md", "docx": ".docx"}[k] for k in expected})
            code, result = self.run_main("demo", "--out", str(Path(temp) / "bad"), "--format", "pdf")
            self.assertEqual(code, 2)
            self.assertFalse((Path(temp) / "bad").exists())

    def test_write_reports_defaults_to_html_and_json(self):
        with tempfile.TemporaryDirectory() as temp:
            paths = write_reports(build_report(demo_data(), load_rates()), Path(temp))
            self.assertEqual(set(paths), {"html", "json"})

    def test_demo_covers_both_views(self):
        data = demo_data()
        report = build_report(data, load_rates(), command="demo")
        self.assertEqual(report["mode"], "usage")
        self.assertEqual({s["agent"] for s in report["sessions"]}, {"claude", "codex"})
        roles = [s["role"] for s in report["sessions"]]
        self.assertGreaterEqual(roles.count("main"), 4)
        subagents = [s for s in report["sessions"] if s["role"] == "subagent"]
        self.assertEqual(len(subagents), 3)
        self.assertEqual(len({s["parent_session_id"] for s in subagents}), 1)
        self.assertTrue(all(s["description"] and s["agent_type"] for s in subagents))
        branch = next(s for s in report["sessions"] if s["role"] == "branch")
        self.assertTrue(branch["ancestor_title"])
        self.assertGreaterEqual(len(report["daily"]), 5)
        self.assertTrue(report["tools"] and report["skills"] and report["tools_by_session"])
        self.assertTrue(any(c.get("autocompact_buffer_tokens") for c in report["contexts"]))
        self.assertTrue(report["data_used"]["scope_text"].startswith("Synthetic demo data: "))
        sub_parent = subagents[0]["parent_session_id"]
        session = build_report(data, load_rates(), session_id=sub_parent, command="demo")
        self.assertEqual(session["mode"], "session")
        self.assertEqual(sum(1 for s in session["sessions"] if s["role"] == "subagent"), 3)
        own = {t["session_id"] for t in session["tools_by_session"]}
        self.assertTrue(own <= {sub_parent} | {s["session_id"] for s in subagents})


if __name__ == "__main__":
    unittest.main()
