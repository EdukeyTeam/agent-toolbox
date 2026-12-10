"""Content-free interchange helpers. No network or credential access."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from typing import Any

SCHEMA_VERSION = 1
LISTS = ("usage", "contexts", "tools", "quotas", "sessions", "sources", "warnings")
COUNTS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens")


def dataset() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, **{key: [] for key in LISTS}}


def digest(*parts: object) -> str:
    return sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:24]


def number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def copilot_preference(sql: list[dict[str, Any]], events: list[dict[str, Any]]) -> tuple[bool, bool]:
    """Return (prefer SQL, discrepancy); alternatives never become additive."""
    def measures(rows):
        values = [sum(r["request_count"] if r.get("request_count") is not None else 1 for r in rows)]
        for key in ("input_tokens", "output_tokens"):
            values.append(sum(r[key] for r in rows) if all(r.get(key) is not None for r in rows) else None)
        return values
    a, b = measures(sql), measures(events)
    usable = any(r.get("input_tokens") is not None or r.get("output_tokens") is not None for r in events)
    def totals(rows, key):
        return sum(r[key] for r in rows) if all(r.get(key) is not None for r in rows) else None
    differs = a != b or any(totals(sql, key) != totals(events, key) for key in COUNTS)
    dominates = all(x is not None and (y is None or x >= y) for x, y in zip(a, b))
    larger = any(x is not None and (y is None or x > y) for x, y in zip(a, b))
    return not usable or (larger and dominates), differs


def timestamp(value: object) -> str | None:
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            dt = datetime.fromtimestamp(value / 1000 if value > 10**11 else value, timezone.utc)
        elif isinstance(value, str) and value:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return None
        else:
            return None
        return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        return None


# Credential shapes that must never reach a report: provider API keys, GitHub, AWS, Slack and Google tokens, JWTs,
# and key-value assignments, including JSON-style quoted keys and quoted values of any length.
CREDENTIAL = re.compile(
    r"(?:(?i:bearer)\s+[A-Za-z0-9._~+/=-]{12,}|\bsk-[A-Za-z0-9_-]{12,}|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|\bAIza[0-9A-Za-z_-]{30,}|\bglpat-[A-Za-z0-9_-]{16,}|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"|[\"']?(?i:api[_-]?key|secret|password|token)[\"']?\s*[:=]\s*(?:\"[^\"]+\"|'[^']+'|\S{8,}))\S*")


def safe_name(value: object, default: str = "unknown") -> str:
    """Only machine identifiers; never accept a command/URL as a tool name."""
    if not isinstance(value, str) or not re.fullmatch(r"[\w.():/@+ -]{1,160}", value):
        return default
    if CREDENTIAL.search(value) or re.search(r"(?i)(?:bearer |https?://|[\\])", value):
        return default
    return value


def compact_json(value: object) -> str:
    """The size basis for structured arguments: compact UTF-8 JSON, as an API request carries it."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def chars_per_token(model: object) -> float:
    """Characters per token of the size heuristic: denser for Claude 4.7+ and 5-family tokenizers."""
    if not isinstance(model, str):
        return 4.0
    # claude-opus-4-7, claude-opus-5-5[1m], claude-sonnet-4-5-20250929, claude-3-5-sonnet: the first one- or
    # two-digit number is the major version, an optional second one (never a date) the minor version.
    match = re.search(r"claude-(?:[a-z]+-)*?(\d{1,2})(?:[-.](\d{1,2}))?(?!\d)", model)
    if not match:
        return 4.0
    major, minor = int(match.group(1)), int(match.group(2) or 0)
    return 3.1 if major >= 5 or (major == 4 and minor >= 7) else 4.0


def estimate_tokens(chars: int | float, model: object = None) -> int:
    """The single character-to-token estimate used by every report section."""
    return round(chars / chars_per_token(model))


# Plausible bounds of the character heuristic: dense prose (/ 6) to code, JSON or non-English text (/ 2).
TOKEN_BOUNDS = (6, 2)
ESTIMATION_NOTE = (f"Token estimates divide characters by 3.1 for Claude 4.7+ and 5-family models and by 4 for other "
                   f"models, in context categories and in the tool and skill tables alike. The true count of a "
                   f"category can lie anywhere between characters / {TOKEN_BOUNDS[0]} and characters / {TOKEN_BOUNDS[1]}: "
                   f"dense English prose needs fewer tokens per character, code, JSON and non-English text more. The "
                   f"JSON keeps these bounds per category (lower_tokens, upper_tokens); the unattributed residual shows "
                   f"how far the estimate is from the measured total.")


def warn(data: dict[str, Any], code: str, source_id: str, line: int | None = None) -> None:
    data["warnings"].append({"id": digest(code, source_id, line), "code": code,
                             "source_id": source_id, "line": line})


def source_info(path: Path, agent: str, device: str = "local", origin: str = "local") -> dict[str, Any]:
    return {"id": digest(agent, str(path.resolve())), "agent": agent, "device": safe_name(device),
            "origin": origin, "contract": "observed-local", "files_seen": 1,
            "files_parsed": 0, "rows_seen": 0, "malformed_rows": 0}


def jsonl(path: Path, data: dict[str, Any], source: dict[str, Any]):
    """Stream one source; invalid lines never enter error messages."""
    try:
        with path.open(encoding="utf-8-sig", errors="strict") as stream:
            for index, line in enumerate(stream, 1):
                source["rows_seen"] += 1
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError("not an object")
                except (ValueError, RecursionError):
                    source["malformed_rows"] += 1
                    warn(data, "malformed_or_partial_line", source["id"], index)
                    continue
                yield index, row
        source["files_parsed"] = 1
    except (OSError, UnicodeError):
        warn(data, "source_unreadable", source["id"])


def text_chars(value: object) -> int:
    """Count visible text, excluding image/base64/encrypted payloads."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        return sum(text_chars(v) for v in value)
    if isinstance(value, dict):
        kind = value.get("type", "")
        if kind in ("image", "image_url", "input_image", "audio", "input_audio"):
            return 0
        return sum(text_chars(value[key]) for key in ("text", "content", "output", "summary") if key in value)
    return 0


def classify_text(text: str, role: str = "user") -> dict[str, int]:
    """Partition recorded text using visible injected tags, without retaining it."""
    mapping = {"skills_instructions": "skill_catalog", "plugins_instructions": "plugin_instructions",
               "user_instructions": "instructions", "INSTRUCTIONS": "instructions",
               "environment_context": "environment", "tools": "tool_schemas",
               "system-reminder": "harness_reminders", "task-notification": "subagent_reports"}
    if role == "user" and SKILL_BODY.match(text):
        # Claude Code injects an invoked skill's text as its own user message.
        return {"loaded_skills": len(text)}
    counts: dict[str, int] = {}
    consumed = 0
    pattern = r"<(" + "|".join(mapping) + r")(?:\s[^>]*)?>[\s\S]*?</\1>"
    # Harnesses inject these tags into input; a reply that quotes one is still a reply.
    for match in (() if role == "assistant" else re.finditer(pattern, text)):
        key = mapping[match.group(1)]
        if key == "harness_reminders":
            # Harness reminders also carry memory files, the skill listing and re-attached tool results.
            if re.search(r"Contents of [^\n]*?\.md\b", match.group()):
                key = "instructions"
            elif "skills are available" in match.group():
                key = "skill_catalog"
            elif re.match(r"<system-reminder>\s*(?:Called the \S+ tool|Result of calling the \S+ tool)", match.group()):
                key = "tool_results"
        counts[key] = counts.get(key, 0) + len(match.group())
        consumed += len(match.group())
    key = "system_prompt" if role == "system" else "instructions" if role == "developer" else (
        "assistant_messages" if role == "assistant" else "user_messages")
    counts[key] = counts.get(key, 0) + len(text) - consumed
    return counts


# Reminders the harness appends to a tool result (a file read ends with a <system-reminder>).
_REMINDER_OPEN, _REMINDER_CLOSE = "<system-reminder>", "</system-reminder>"


def _trailing_reminders_start(text: str) -> int:
    """Where the reminder blocks appended at the end of text begin, with the whitespace before them; len(text) if none.

    A linear scan from the end: a regex search here backtracks quadratically over long whitespace runs."""
    cut = end = len(text.rstrip())
    found = False
    while text.endswith(_REMINDER_CLOSE, 0, end):
        start = text.rfind(_REMINDER_OPEN, 0, end - len(_REMINDER_CLOSE) + 1)
        if start < 0:
            break
        found = True
        cut = end = len(text[:start].rstrip())
    return cut if found else len(text)


def tool_result_sizes(value: object, category: str = "tool_results") -> dict[str, int]:
    """Sizes of a tool result's text, as text_chars counts it, with appended reminders classified apart."""
    counts: dict[str, int] = {}
    def visit(part: object) -> None:
        if isinstance(part, str):
            cut = _trailing_reminders_start(part)
            if cut < len(part):
                for name, n in classify_text(part[cut:], "tool").items():
                    # The whitespace between appended blocks belongs to the result.
                    name = category if name == "user_messages" else name
                    counts[name] = counts.get(name, 0) + n
            counts[category] = counts.get(category, 0) + cut
        elif isinstance(part, list):
            for item in part:
                visit(item)
        elif isinstance(part, dict) and part.get("type", "") not in (
                "image", "image_url", "input_image", "audio", "input_audio"):
            for key in ("text", "content", "output", "summary"):
                if key in part:
                    visit(part[key])
    visit(value)
    return {name: n for name, n in counts.items() if n}


# Paragraph openings of harness-injected system text (Claude Code system-role messages). A section
# runs until the next recognized opening; unrecognized text stays a harness reminder.
SYSTEM_SECTIONS = (
    (r"Contents of [^\n]*?\.md\b|Codebase and user instructions", "instructions"),
    (r"# Output Style\b|\S+ output style is active", "instructions"),
    (r"Base directory for this skill:|The following skills were invoked|### Skill: ", "loaded_skills"),
    (r"The following skills are available|[^\n]{0,40}skills are available for use", "skill_catalog"),
    (r"# MCP Server Instructions", "mcp_instructions"),
    (r"The following deferred tools are now available", "deferred_tool_list"),
    (r"# Environment\b|<env>", "environment"),
    (r"<system-reminder>\s*(?:Called the \S+ tool|Result of calling the \S+ tool)", "tool_results"),
    (r"Note: \S+ was read before|<tools-used-before-summary>|SessionStart hook|\[SYSTEM NOTIFICATION|"
     r"Task \S+ \(type:|Today's date is|<system-reminder>", "harness_reminders"),
)
_SECTION_START = re.compile(r"(?:\A|\n\n)(?=" + "|".join("(" + p + ")" for p, _ in SYSTEM_SECTIONS) + ")")


SKILL_BODY = re.compile(r"\s*(?:Base directory for this skill:\s*(\S+)|### Skill: ([^\n]+))")


def skill_name(section: str) -> str | None:
    """The skill a loaded-skill section belongs to: the heading name or the base directory's last part."""
    match = SKILL_BODY.match(section)
    if not match:
        return None
    name = (match.group(2) or re.split(r"[/\\]", match.group(1).rstrip("/\\"))[-1]).strip()
    return safe_name(name, "") or None


def classify_system_text(text: str, skills: dict[str, int] | None = None) -> dict[str, int]:
    """Split harness-injected system text into categories by known section openings.

    The harness concatenates sections (skills, deferred tools, MCP instructions, environment) into
    one block, so each recognized opening starts a new section. `skills` receives per-skill sizes.
    """
    counts: dict[str, int] = {}
    position, key = 0, "harness_reminders"
    def close(end: int) -> None:
        if end > position:
            counts[key] = counts.get(key, 0) + end - position
            name = skill_name(text[position:end]) if key == "loaded_skills" and skills is not None else None
            if name:
                skills[name] = skills.get(name, 0) + end - position
    for match in _SECTION_START.finditer(text):
        close(match.start())
        position = match.start()
        key = SYSTEM_SECTIONS[next(i for i, g in enumerate(match.groups()) if g is not None)][1]
    close(len(text))
    return counts


def clean_title(value: object, limit: int = 120) -> str | None:
    """A display title: inert text without control characters or credential-like strings."""
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f\u0085\u2028\u2029]+", " ", value)).strip()
    # URL userinfo (postgres://user:pass@host) is a credential whatever its shape.
    text = re.sub(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@]+@", r"\1[redacted]@", text)
    text = CREDENTIAL.sub("[redacted]", text)
    if not text or not text.replace("[redacted]", "").strip(" .,:;-"):
        return None
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


TITLE_RANK = {"custom": 2, "thread_name": 1, "ai": 1}


def prefer_title(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """Whether a session copy's title replaces the current one: a user rename outranks a generated
    title or thread name; within one rank the copy with the later activity wins."""
    if not new.get("title"):
        return False
    if not old.get("title"):
        return True
    rank_new, rank_old = TITLE_RANK.get(new.get("title_source"), 0), TITLE_RANK.get(old.get("title_source"), 0)
    if rank_new != rank_old:
        return rank_new > rank_old
    return (new.get("end") or "") >= (old.get("end") or "")


HIERARCHY_FIELDS = ("parent_session_id", "ancestor_session_id", "description", "agent_type", "subagent_model")
ROLES = ("main", "subagent", "branch")


def merge_hierarchy(old: dict[str, Any], new: dict[str, Any]) -> None:
    """Two copies of one session record: keep every recorded hierarchy field; a recorded subagent or branch role
    outranks a default main role, and the larger count of excluded copied requests wins.

    An explicit branch role settles the lineage: a collector version without branches recorded a fork as a subagent of
    the session it copied history from, and a copy that still carries that parent must not turn the branch back."""
    authority = new if new.get("role") == "branch" else old if old.get("role") == "branch" else None
    for field in HIERARCHY_FIELDS:
        if authority is not None and field in ("parent_session_id", "ancestor_session_id"):
            old[field] = authority.get(field)
        elif old.get(field) is None and new.get(field) is not None:
            old[field] = new[field]
    if new.get("role") in ("subagent", "branch") and old.get("role") in (None, "main"):
        old["role"] = new["role"]
    elif old.get("role") is None and new.get("role") is not None:
        old["role"] = new["role"]
    counts = [n for n in (number(old.get("inherited_requests_excluded")), number(new.get("inherited_requests_excluded"))) if n is not None]
    if counts:
        old["inherited_requests_excluded"] = max(counts)


def context_observation(agent: str, session_id: str, observed_at: str | None,
                        chars: dict[str, int], used_tokens: int | None,
                        window_tokens: int | None, compactions: int = 0,
                        model: str = "unknown", qualities: dict[str, str] | None = None,
                        **extra: Any) -> dict[str, Any]:
    ratio = chars_per_token(model)
    low, high = TOKEN_BOUNDS
    categories = [{"name": name, "characters": count, "estimated_tokens": estimate_tokens(count, model),
                   "lower_tokens": round(count / low), "upper_tokens": round(count / high),
                   "quality": (qualities or {}).get(name, "estimated")} for name, count in sorted(chars.items()) if count]
    visible = sum(row["estimated_tokens"] for row in categories)
    return {"id": digest("context", agent, session_id, observed_at, compactions), "agent": agent,
            "session_id": session_id, "observed_at": observed_at, "used_tokens": used_tokens,
            "window_tokens": window_tokens, "basis": "input_plus_output" if agent == "codex" else "input_only",
            "provider_percent": None, "computed_percent": (100 * used_tokens / window_tokens
                if used_tokens is not None and window_tokens else None),
            "categories": categories, "visible_estimated_tokens": visible,
            "unattributed_tokens": used_tokens - visible if used_tokens is not None else None,
            "compactions": compactions, "model": model, "quality": "reported" if used_tokens is not None else "unavailable",
            "estimation_method": f"visible characters / {ratio}; range characters / {low} to / {high}",
            "retention_status": "recorded-visible-history", **extra}
