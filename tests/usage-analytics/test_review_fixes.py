"""Regressions for the PR #43 review findings (report views, ADR-002). Synthetic data only."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "agent-usage-analytics" / "scripts"))
from agent_usage import demo_data, main
from usage_accounting import build_report, load_rates
from usage_collectors import collect
from usage_render import parse_formats, render_markdown, session_tree, short_id, write_reports
from usage_store import Ledger, normalize_import
import test_collectors as fixtures
from test_collectors import T0, T1, T2, T3, cx_counts, meta, snapshot, turn
from test_report_views import CHILD, FORK, PARENT, claude_row


def usage(sid, inp, at=T1, parent=None, model="claude-opus-5-5", agent="claude", rid=None):
    return {"agent": agent, "session_id": sid, "parent_session_id": parent, "input_tokens": inp, "output_tokens": 10,
            "timestamp": at, "model": model, "request_id": rid or f"{sid}-{inp}"}


def tool_rows(sid, uid, at, fork=None):
    """An assistant row calling Read and the Skill tool, and the user row with both results."""
    use = {"type": "assistant", "sessionId": sid, "timestamp": at, "uuid": "u-use-" + uid, "message": {
        "id": "msg-tools-" + uid, "role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu-read-" + uid, "name": "Read", "input": {"file_path": "/example/a.py"}},
            {"type": "tool_use", "id": "toolu-skill-" + uid, "name": "Skill", "input": {"skill": "write-adr"}}]}}
    result = {"type": "user", "sessionId": sid, "timestamp": at, "uuid": "u-res-" + uid, "message": {
        "role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu-read-" + uid, "content": "print('hello')"},
            {"type": "tool_result", "tool_use_id": "toolu-skill-" + uid, "content": "Launching skill"}]}}
    if fork:
        for row in (use, result):
            row["forkedFrom"] = {"sessionId": fork, "messageUuid": row["uuid"]}
    return [use, result]


class BranchCopies(unittest.TestCase):
    setUp = fixtures.CollectorTests.setUp
    tearDown = fixtures.CollectorTests.tearDown
    write = fixtures.CollectorTests.write

    def test_claude_branch_does_not_reown_copied_tools_compactions_or_start(self):
        boundary = {"type": "system", "subtype": "compact_boundary", "sessionId": "br", "timestamp": T0, "uuid": "u-cb",
                    "forkedFrom": {"sessionId": "anc", "messageUuid": "u-cb"}}
        self.write("projects/p/branch.jsonl", [boundary] + tool_rows("br", "1", T0, fork="anc")
                   + [claude_row("m1", "br", at=T1, fork="anc"), claude_row("m2", "br", inp=500, at=T3)])
        data = collect("claude", self.root)
        session = data["sessions"][0]
        self.assertEqual(session["role"], "branch")
        self.assertEqual(data["tools"], [], "copied Read and Skill calls were invoked in the ancestor")
        self.assertEqual(session["compactions"], 0, "the copied compaction happened in the ancestor")
        self.assertTrue(session["start"].startswith(T3[:19]), "the branch starts with its own rows, not the copied ones")
        # The copied calls stay part of the branch's visible context.
        categories = {c["name"]: c.get("characters") for c in data["contexts"][0]["categories"]}
        self.assertGreater(categories.get("tool_results") or 0, 0)

    def test_claude_branch_still_records_its_own_tools(self):
        self.write("projects/p/branch.jsonl", tool_rows("br", "1", T0, fork="anc") + tool_rows("br", "2", T2)
                   + [claude_row("m2", "br", inp=500, at=T3)])
        data = collect("claude", self.root)
        names = sorted((t["kind"], t["name"]) for t in data["tools"])
        self.assertEqual(names, [("skill", "write-adr"), ("tool", "Read"), ("tool", "Skill")])


    def test_codex_session_report_survives_malformed_parent_ids_in_unrelated_rollouts(self):
        bad = {"type": "session_meta", "timestamp": T0, "payload": {"id": FORK, "source": {
            "subagent": {"thread_spawn": {"parent_thread_id": {"bad": 1}}}}}}
        self.write(f".codex/sessions/rollout-{FORK}.jsonl", [bad])
        self.write(f".codex/sessions/rollout-{PARENT}.jsonl", [meta(PARENT), turn(), snapshot(cx_counts(100))])
        data = collect("codex", self.root / ".codex", session=PARENT)
        self.assertEqual([s["session_id"] for s in data["sessions"]], [PARENT])

    def test_codex_subagent_rollout_naming_itself_with_thread_id_is_collected(self):
        self.write(f".codex/sessions/rollout-{PARENT}.jsonl", [meta(PARENT), turn(), snapshot(cx_counts(100))])
        self.write(f".codex/sessions/rollout-{CHILD}.jsonl", [
            {"type": "session_meta", "timestamp": T0, "payload": {"thread_id": CHILD, "source": {
                "subagent": {"thread_spawn": {"parent_thread_id": PARENT, "depth": 1}}}}}, turn(), snapshot(cx_counts(50))])
        data = collect("codex", self.root / ".codex", session=PARENT)
        self.assertEqual({s["session_id"] for s in data["sessions"]}, {PARENT, CHILD})

    def test_codex_replay_detection_reads_the_forked_rollout_not_the_spawn_parent(self):
        # A subagent spawned by PARENT whose history was copied from FORK: the replayed snapshots are FORK's.
        spawn = {"subagent": {"thread_spawn": {"parent_thread_id": PARENT, "depth": 1}}}
        self.write(f".codex/sessions/rollout-{PARENT}.jsonl", [meta(PARENT), turn(), snapshot(cx_counts(10))])
        self.write(f".codex/sessions/rollout-{FORK}.jsonl", [meta(FORK), snapshot(cx_counts(100)), snapshot(cx_counts(500), at=T2)])
        child = self.write(f".codex/sessions/rollout-{CHILD}.jsonl", [
            meta(CHILD, source=spawn, forked_from_id=FORK), snapshot(cx_counts(100)), snapshot(cx_counts(500), at=T2),
            snapshot(cx_counts(550, 20), cx_counts(50, 10), at=T3)])
        data = collect("codex", child)
        self.assertEqual([r["input_tokens"] for r in data["usage"]], [50], "only the subagent's own request counts")
        self.assertEqual(data["sessions"][0]["parent_session_id"], PARENT, "the spawn parent still groups it")


class LegacyLedger(unittest.TestCase):
    """A ledger written before branches were recorded: a fork was stored as a subagent of the session it copied from."""
    setUp = fixtures.CollectorTests.setUp
    tearDown = fixtures.CollectorTests.tearDown
    write = fixtures.CollectorTests.write

    @staticmethod
    def as_recorded_before(data, sid, fork=False):
        older = json.loads(json.dumps(data))
        for record in older["sessions"]:
            if record["session_id"] == sid:
                if fork:
                    record["parent_session_id"] = record.pop("ancestor_session_id")
                for field in ("role", "ancestor_session_id", "inherited_requests_excluded"):
                    record.pop(field, None)
        for kind in ("usage", "contexts"):
            for row in older[kind]:
                if row.get("session_id") == sid and fork:
                    row["parent_session_id"] = PARENT
        return older

    def test_codex_fork_stored_as_a_subagent_becomes_a_branch_once_collected_again(self):
        self.write(f".codex/sessions/rollout-{PARENT}.jsonl", [meta(PARENT), turn(), snapshot(cx_counts(100))])
        # The fork replays its ancestor's snapshot, then records a request of its own.
        self.write(f".codex/sessions/rollout-{FORK}.jsonl", [meta(FORK, forked_from_id=PARENT), turn(),
                   snapshot(cx_counts(100)), snapshot(cx_counts(170), at=T2)])
        fresh = collect("codex", self.root / ".codex")
        self.assertEqual({(r["session_id"], r["input_tokens"]) for r in fresh["usage"]}, {(PARENT, 100), (FORK, 70)})
        ledger = Ledger(self.root / "history.sqlite")
        try:
            ledger.add(self.as_recorded_before(fresh, FORK, fork=True))
            before = build_report(ledger.read(), load_rates(), session_id=PARENT)
            ledger.add(fresh)
            stored = ledger.read()
        finally:
            ledger.close()
        self.assertEqual({s["session_id"] for s in before["sessions"]}, {PARENT, FORK}, "the old ledger rolls the fork into its ancestor")
        fork = next(s for s in stored["sessions"] if s["session_id"] == FORK)
        self.assertEqual((fork["role"], fork["parent_session_id"], fork["ancestor_session_id"]), ("branch", None, PARENT))
        report = build_report(stored, load_rates(), session_id=PARENT)
        self.assertEqual({s["session_id"] for s in report["sessions"]}, {PARENT}, "the fork is no longer part of its ancestor's session report")
        self.assertEqual(report["summary"]["requests"], 1)
        period = {s["session_id"]: s["role"] for s in build_report(stored, load_rates())["sessions"]}
        self.assertEqual(period, {PARENT: "main", FORK: "branch"})

    def test_claude_request_recorded_under_a_branch_moves_to_its_ancestor(self):
        self.write("projects/p/main.jsonl", [claude_row("m1", "main")])
        self.write("projects/p/branch.jsonl", [claude_row("m1", "branch", fork="main"), claude_row("b1", "branch")])
        fresh = collect("claude", self.root)
        older = self.as_recorded_before(fresh, "branch")
        # The earlier collector attributed a copied request to whichever transcript it read first.
        copied = next(r for r in fresh["usage"] if r["session_id"] == "main")
        next(r for r in older["usage"] if r["id"] == copied["id"])["session_id"] = "branch"
        ledger = Ledger(self.root / "history.sqlite")
        try:
            ledger.add(older)
            before = {s["session_id"]: s["requests"] for s in build_report(ledger.read(), load_rates())["sessions"]}
            ledger.add(fresh)
            stored = ledger.read()
        finally:
            ledger.close()
        self.assertEqual(before, {"branch": 2}, "the old ledger counts the ancestor's request in the branch")
        after = {s["session_id"]: s["requests"] for s in build_report(stored, load_rates())["sessions"]}
        self.assertEqual(after, {"main": 1, "branch": 1}, "a request is counted once, in the session that made it")


class SessionCounts(unittest.TestCase):
    setUp = fixtures.CollectorTests.setUp
    tearDown = fixtures.CollectorTests.tearDown
    write = fixtures.CollectorTests.write

    def test_period_counts_only_sessions_with_usage_and_never_adopts_undated_sessions(self):
        data = normalize_import({"schema_version": 1, "usage": [usage("busy", 100, at="2026-11-03T10:00:00Z")], "sessions": [
            {"agent": "claude", "session_id": "busy", "start": "2026-11-03T09:00:00Z", "end": "2026-11-03T11:00:00Z"},
            {"agent": "claude", "session_id": "idle", "start": "2026-11-04T09:00:00Z", "end": "2026-11-04T09:05:00Z"},
            {"agent": "claude", "session_id": "undated"},
            {"agent": "codex", "session_id": "earlier", "start": "2026-10-01T09:00:00Z", "end": "2026-10-01T10:00:00Z"}]})
        report = build_report(data, load_rates(), since="2026-11-01", until="2026-12-01")
        used = report["data_used"]
        self.assertEqual(report["summary"]["sessions"], 1)
        self.assertEqual(used["sessions_included"], {"main": 1, "subagent": 0, "branch": 0})
        self.assertEqual(used["agents"], ["claude"])
        self.assertIn("1 session in this period recorded no usage and is not counted.", used["known_gaps"])

    def test_period_report_does_not_count_a_session_seen_only_by_its_context(self):
        data = normalize_import({"schema_version": 1, "usage": [usage("busy", 100, at="2026-11-03T10:00:00Z")], "sessions": [
            {"agent": "claude", "session_id": "busy", "start": "2026-11-03T09:00:00Z", "end": "2026-11-03T11:00:00Z"},
            {"agent": "codex", "session_id": "quiet", "start": "2026-11-04T09:00:00Z", "end": "2026-11-04T09:05:00Z", "role": "main"}],
            "contexts": [{"agent": "codex", "session_id": "quiet", "observed_at": "2026-11-04T09:05:00Z", "model": "gpt-5",
                          "categories": [], "used_tokens": None}]})
        report = build_report(data, load_rates(), since="2026-11-01", until="2026-12-01")
        used = report["data_used"]
        self.assertEqual(report["summary"]["sessions"], 1)
        self.assertEqual(used["sessions_included"], {"main": 1, "subagent": 0, "branch": 0})
        self.assertIn("1 session in this period recorded no usage and is not counted.", used["known_gaps"])
        # The same observation is the whole subject of that session's own report.
        self.assertEqual(build_report(data, load_rates(), session_id="quiet")["summary"]["sessions"], 1)

    def test_report_for_one_subagent_does_not_count_itself_as_its_subagent(self):
        data = normalize_import({"schema_version": 1, "usage": [usage("main", 100), usage("agent-a1", 50, parent="main")],
            "sessions": [{"agent": "claude", "session_id": "main", "role": "main"},
                         {"agent": "claude", "session_id": "agent-a1", "parent_session_id": "main", "role": "subagent",
                          "description": "Map the modules"}]})
        report = build_report(data, load_rates(), session_id="agent-a1")
        self.assertEqual(report["data_used"]["scope_text"], "One Claude Code session")
        tree = session_tree(report)
        self.assertEqual([r["session_id"] for r in tree], ["agent-a1"], "the selected subagent heads its own tree")
        self.assertIn("## Session tree", render_markdown(report))

    def test_nested_subagents_belong_to_the_selected_session(self):
        data = normalize_import({"schema_version": 1, "usage": [
            usage("main", 100), usage("child", 50, parent="main"), usage("grandchild", 20, parent="child"),
            usage("other", 999)], "sessions": [
            {"agent": "codex", "session_id": "main", "role": "main"},
            {"agent": "codex", "session_id": "child", "parent_session_id": "main", "role": "subagent"},
            {"agent": "codex", "session_id": "grandchild", "parent_session_id": "child", "role": "subagent"},
            # A malformed parent cycle never loops.
            {"agent": "codex", "session_id": "loop-a", "parent_session_id": "loop-b", "role": "subagent"},
            {"agent": "codex", "session_id": "loop-b", "parent_session_id": "loop-a", "role": "subagent"}]})
        for row in data["usage"]:
            row["agent"] = "codex"
        report = build_report(data, load_rates(), session_id="main")
        self.assertEqual(report["summary"]["requests"], 3)
        self.assertEqual(sorted(s["session_id"] for s in report["sessions"]), ["child", "grandchild", "main"])
        self.assertEqual([r["session_id"] for r in session_tree(report)][0], "main")
        self.assertEqual(len(session_tree(report)), 3)
        build_report(data, load_rates(), session_id="loop-a")

    def test_codex_session_report_collects_subagents_to_any_depth(self):
        grand = "44444444-4444-4444-8444-444444444444"
        self.write(f".codex/sessions/rollout-{PARENT}.jsonl", [meta(PARENT), turn(), snapshot(cx_counts(100))])
        self.write(f".codex/sessions/rollout-{CHILD}.jsonl", [
            meta(CHILD, source={"subagent": {"thread_spawn": {"parent_thread_id": PARENT, "depth": 1}}}), turn(), snapshot(cx_counts(50))])
        self.write(f".codex/sessions/rollout-{grand}.jsonl", [
            meta(grand, source={"subagent": {"thread_spawn": {"parent_thread_id": CHILD, "depth": 2}}}), turn(), snapshot(cx_counts(30))])
        self.write(f".codex/sessions/rollout-{FORK}.jsonl", [meta(FORK, forked_from_id=PARENT), turn(), snapshot(cx_counts(70))])
        selected = collect("codex", self.root / ".codex", session=PARENT)
        self.assertEqual({s["session_id"] for s in selected["sessions"]}, {PARENT, CHILD, grand}, "a grandchild is not dropped")
        with tempfile.TemporaryDirectory() as out, contextlib.redirect_stdout(io.StringIO()):
            code = main(["session", "--source", f"codex={self.root / '.codex'}", "--session", PARENT, "--out", out])
            self.assertEqual(code, 0)
            report = json.loads((Path(out) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(s["session_id"] for s in report["sessions"]), sorted([CHILD, PARENT, grand]))
        self.assertEqual(report["summary"]["requests"], 3)

    def test_session_report_keeps_a_same_named_session_of_another_agent_apart(self):
        data = normalize_import({"schema_version": 1, "usage": [usage("main", 100), usage("worker", 50, parent="main"),
            usage("worker", 900, agent="codex", rid="codex-worker")], "sessions": [
            {"agent": "claude", "session_id": "main", "role": "main"},
            {"agent": "claude", "session_id": "worker", "parent_session_id": "main", "role": "subagent"},
            {"agent": "codex", "session_id": "worker", "role": "main"}]})
        report = build_report(data, load_rates(), session_id="main")
        self.assertEqual({(s["agent"], s["session_id"]) for s in report["sessions"]},
                         {("claude", "main"), ("claude", "worker")}, "an unrelated Codex session with the same ID stays apart")
        self.assertEqual(report["summary"]["input_tokens"], 150)

    def test_branch_ancestor_from_another_agent_is_not_in_scope(self):
        data = normalize_import({"schema_version": 1, "usage": [usage("x", 100, agent="codex"), usage("br", 10)], "sessions": [
            {"agent": "codex", "session_id": "x", "role": "main"},
            {"agent": "claude", "session_id": "br", "role": "branch", "ancestor_session_id": "x"}]})
        gaps = build_report(data, load_rates())["data_used"]["known_gaps"]
        self.assertTrue(any("ancestor session that is not in this report" in g for g in gaps), gaps)

    def test_a_branch_with_only_copied_requests_keeps_its_lineage_on_its_context(self):
        data = normalize_import({"schema_version": 1, "usage": [usage("anc", 100)], "sessions": [
            {"agent": "claude", "session_id": "anc", "role": "main", "title": "Ancestor"},
            {"agent": "claude", "session_id": "br", "role": "branch", "ancestor_session_id": "anc", "inherited_requests_excluded": 1}],
            "contexts": [{"agent": "claude", "session_id": "br", "observed_at": T1, "model": "claude-opus-5-5",
                          "categories": [], "used_tokens": None}]})
        report = build_report(data, load_rates(), session_id="br")
        context = report["contexts"][0]
        self.assertEqual((context["role"], context["ancestor_session_id"], context["ancestor_title"]), ("branch", "anc", "Ancestor"))


class PromptsAndMarkdown(unittest.TestCase):
    def test_most_expensive_session_prompt_ranks_by_tree_cost(self):
        data = normalize_import({"schema_version": 1, "usage": [
            usage("small-main", 1_000_000), usage("agent-big", 3_000_000, parent="small-main"), usage("solo", 2_000_000)],
            "sessions": [{"agent": "claude", "session_id": "small-main", "role": "main"},
                         {"agent": "claude", "session_id": "agent-big", "parent_session_id": "small-main", "role": "subagent"},
                         {"agent": "claude", "session_id": "solo", "role": "main"}]})
        prompts = build_report(data, load_rates())["next_prompts"]
        self.assertIn("Analyze the most expensive session in detail (claude:small-main)", prompts)

    def test_session_tree_markdown_keeps_unknown_costs_unknown(self):
        data = normalize_import({"schema_version": 1, "usage": [
            usage("main", 100, model="unpriced-model-x"), usage("agent-a1", 50, parent="main", model="unpriced-model-x")],
            "sessions": [{"agent": "claude", "session_id": "main", "role": "main"},
                         {"agent": "claude", "session_id": "agent-a1", "parent_session_id": "main", "role": "subagent",
                          "subagent_model": "opus"}]})
        report = build_report(data, load_rates(), session_id="main")
        total = next(line for line in render_markdown(report).splitlines() if line.startswith("| TOTAL"))
        self.assertNotIn("$0.00", total)
        self.assertTrue(all(r["tree_cost_share"] is None for r in session_tree(report)))
        partial = normalize_import({"schema_version": 1, "usage": [
            usage("main", 1_000_000), usage("agent-a1", 50, parent="main", model="unpriced-model-x")],
            "sessions": [{"agent": "claude", "session_id": "main", "role": "main"},
                         {"agent": "claude", "session_id": "agent-a1", "parent_session_id": "main", "role": "subagent"}]})
        report = build_report(partial, load_rates(), session_id="main")
        tree = {r["session_id"]: r["tree_cost_share"] for r in session_tree(report)}
        self.assertEqual(tree, {"main": 100.0, "agent-a1": None}, "an unpriced subagent has an unknown share, not 0%")
        self.assertIn("| TOTAL (priced requests only) |", render_markdown(report))

    def test_session_tree_markdown_marks_a_total_partial_when_part_of_a_session_is_unpriced(self):
        data = normalize_import({"schema_version": 1, "usage": [
            usage("main", 100), usage("main", 50, model="unpriced-model-x", rid="main-unpriced")],
            "sessions": [{"agent": "claude", "session_id": "main", "role": "main"}]})
        text = render_markdown(build_report(data, load_rates(), session_id="main"))
        self.assertIn("| TOTAL (priced requests only) |", text)
        self.assertIn("Share of priced cost", text)

    def test_most_expensive_session_prompt_carries_the_full_session_id(self):
        top = "88349cb5-129a-4815-9ba6-af69b8761e42"
        data = normalize_import({"schema_version": 1, "usage": [usage(top, 500), usage("small-main", 10)], "sessions": [
            {"agent": "claude", "session_id": top, "role": "main"}, {"agent": "claude", "session_id": "small-main", "role": "main"}]})
        self.assertIn(f"Analyze the most expensive session in detail (claude:{top})", build_report(data, load_rates())["next_prompts"])

    def test_session_tree_markdown_shows_the_observed_model_not_the_alias(self):
        data = normalize_import({"schema_version": 1, "usage": [usage("main", 100), usage("agent-a1", 50, parent="main")],
            "sessions": [{"agent": "claude", "session_id": "main", "role": "main"},
                         {"agent": "claude", "session_id": "agent-a1", "parent_session_id": "main", "role": "subagent",
                          "subagent_model": "opus"}]})
        markdown = render_markdown(build_report(data, load_rates(), session_id="main"))
        row = next(line for line in markdown.splitlines() if line.startswith("| Subagent:"))
        self.assertIn("claude-opus-5-5", row)
        self.assertNotIn("| opus |", row)

    def test_short_ids_keep_eight_characters_after_known_prefixes(self):
        self.assertEqual(short_id("agent-a5daa0ed12345678"), "agent-a5daa0ed")
        self.assertEqual(short_id("item-a1b2c3d4e5"), "item-a1b2c3d4e5")
        self.assertEqual(short_id("claude:item-a1b2c3d4e5f6a7b8"), "claude:item-a1b2c3d4")
        self.assertEqual(short_id("5f1c2a90-7e4b-4c1d-9a51-2b7c0e9d1a01"), "5f1c2a90")


class FormatsAndCli(unittest.TestCase):
    def run_main(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(list(args))
        return code, stderr.getvalue()

    def test_format_typos_are_rejected_even_with_all(self):
        for value in ("all,pdf", ",", " , "):
            with self.assertRaises(ValueError, msg=value):
                parse_formats(value)
        self.assertEqual(parse_formats("all"), ("html", "json", "markdown", "docx"))

    def test_share_version_refuses_a_directory_with_unshared_files_it_would_not_replace(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "run"
            write_reports(build_report(demo_data(), load_rates()), out, formats=("all",) and ("html", "json", "markdown", "docx"))
            shared = build_report(demo_data(), load_rates(), share=True)
            with self.assertRaises(ValueError):
                write_reports(shared, out)
            self.assertIn("Refactor the billing export pipeline", (out / "report.md").read_text(encoding="utf-8"))
            paths = write_reports(shared, out, formats=("html", "json", "markdown", "docx"))
            self.assertEqual(set(paths), {"html", "json", "markdown", "docx"}, "replacing every file is allowed")
            self.assertNotIn("Refactor the billing export pipeline", (out / "report.md").read_text(encoding="utf-8"))

    def test_agent_option_outside_snapshot_is_an_error_not_a_silent_all_agents_report(self):
        with tempfile.TemporaryDirectory() as temp:
            code, err = self.run_main("demo", "--agent", "codex", "--out", str(Path(temp) / "x"))
            self.assertEqual(code, 2)
            self.assertIn("--agent applies to snapshot only", err)
            self.assertFalse((Path(temp) / "x").exists())


if __name__ == "__main__":
    unittest.main()
