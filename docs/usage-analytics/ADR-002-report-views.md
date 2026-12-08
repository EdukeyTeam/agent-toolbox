# ADR-002 - One report app with Overview and Session view

Date: 2026-12-08

Status: accepted by the repository owner. Requirements: [PRD.md](PRD.md). Accounting and storage: [ADR-001](ADR-001-accounting-and-storage.md).

## Context

Reports mixed scopes: a single-session report showed a session picker full of subagent IDs, period-wide sections and the session's own context map on one page, and nothing stated which data the report was built from. Subagents appeared as peers of their main session. Users ask in many ways ("analyze this session", "how much did I use this month", "only Codex last week", "which sessions were most expensive") and the skill did not tell them which reports exist.

## Decision

1. **One offline HTML app, two views.** The same `dashboard.html` renders an **Overview** (many sessions over a period) and a **Session view** (one main session and its subagents). Both views use the same components: scope header, data-used strip, KPI cards, trend chart, ranked tables with TOTAL rows and title + short ID labels, context map with compact legend, tools and skills tables, session tree, insights and methodology. Each component receives a data set filtered by the view; no component reads a scope other than the one its heading states.
2. **Drill-down.** In Overview, the sessions table lists main sessions; subagents roll up into their parent with a count. Selecting a session opens Session view for that session tree in the same file, and a back link returns to Overview. URL hash state (`#session=<id>`) keeps the view on reload.
3. **Session reports stay focused.** `session` collects only the selected session and its subagents. It opens directly in Session view without an Overview link. The report suggests the period report as a next step instead of collecting it.
4. **Subagents are children, never peers.** A subagent is grouped under the main session that started it and labeled by its recorded description, type and model where the agent records them (Claude Code `subagents/agent-<id>.meta.json`, Codex spawn metadata). The main session is selected by default.
5. **Branches and resumes are linked, not added.** When a source records that a session was branched or resumed from another, the report names the ancestor and does not add its usage by default, because several branches can share it. Including the whole conversation is an explicit option.
6. **Data used is always visible.** A short strip under the header states the scope in words (for example "one session and its 36 subagents" or "all Claude and Codex sessions, 2026-12-01 to 2026-12-31"), and a full panel near the end lists agents and source roots, sessions included with their role, files and rows read, malformed or excluded inputs and known gaps. Paths are hidden in share mode.
7. **Next steps are offered.** Every report ends with "Ask next" prompts the user can copy to their agent: the session in detail, the month across all sessions, a comparison with the previous period, one agent only, a share version.
8. **HTML is the primary file.** Each run writes `report.html` and `report.json`. JSON stays the machine-readable record used for the agent's chat summary, comparisons and re-rendering. Markdown and DOCX are written only when requested with `--format`.

## Consequences

- One rendering path: fixes land in both views at once. The dashboard grows a small view router and a session-tree data structure instead of a second page.
- The report object gains a session hierarchy (`parent_session_id`, role, description, agent type, branch ancestor) and a data-used block. Older reports without these fields still render, with subagents shown flat and the data-used panel built from coverage.
- Default output changes from DOCX-first to HTML-first. SKILL.md, the PRD output behavior and the delivery instructions change with it.
- The skill must tell users which reports exist. SKILL.md gains a short menu of example requests and one scoping question for ambiguous requests.

## Review triggers

Revisit if a second agent records a different hierarchy model (for example nested subagents several levels deep), if report files grow beyond what an offline browser handles comfortably, or if users mainly need the DOCX format.
