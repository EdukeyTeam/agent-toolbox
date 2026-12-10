"""Per-observation pricing, aggregation and guarded quota comparisons."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import secrets
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from usage_common import (COUNTS, ESTIMATION_NOTE, LISTS, ROLES, copilot_preference, dataset, digest, estimate_tokens,
                          merge_hierarchy, number, prefer_title, safe_name, timestamp)
from usage_attribution import attribution_rank


# Measurements, the values derived from them and the description of how the categories were composed are
# replaced together, never mixed across copies.
CONTEXT_MEASUREMENT_FIELDS = {"used_tokens", "window_tokens", "provider_percent", "computed_percent", "categories",
                              "visible_estimated_tokens", "unattributed_tokens", "quality", "capacity_basis",
                              "composition_source", "request_log_messages", "request_log_unresolved_messages",
                              "deferred_tools", "deferred_tool_characters", "shape_recorded", "estimation_method",
                              "retention_status", "non_text_blocks", "loaded_skill_sizes"}
ATTRIBUTION_FIELDS = ("model", "reported_model", "provider", "model_attribution", "speed", "inference_geo", "service_tier")


def _measured(context: dict[str, Any]) -> int:
    return sum(context.get(f) is not None for f in ("used_tokens", "window_tokens", "provider_percent"))


def _reconcile_legacy_endpoints(rows: list[dict[str, Any]], warnings: list[dict[str, Any]], sid: object) -> list[dict[str, Any]]:
    """Legacy Codex rows are deltas between cumulative snapshots, each computed within one file.

    A rotated or re-collected file restarts from its own first snapshot, so the same cumulative state
    (identical timestamps are not required) would be counted again. Across all sources and ledger runs,
    keep one row per cumulative endpoint and re-derive each delta from the preceding endpoint. A row whose
    totals decrease is a reset and keeps its own recorded delta, as do counters without a stored total.
    """
    legacy = [r for r in rows if r.get("accounting_mode") == "codex_legacy_snapshot_delta"]
    if len(legacy) < 2:
        return rows
    def endpoint(r):
        return r.get("legacy_total_input_tokens"), r.get("legacy_total_output_tokens")
    ordered = sorted(legacy, key=lambda r: (r.get("timestamp") or "", endpoint(r)[0] or 0, endpoint(r)[1] or 0))
    kept: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    changed = False
    for row in ordered:
        if None not in endpoint(row) and endpoint(row) in seen:
            changed = True
            continue
        seen.add(endpoint(row))
        prev = kept[-1] if kept else None
        if prev is not None and None not in endpoint(row) and None not in endpoint(prev) and all(
                a >= b for a, b in zip(endpoint(row), endpoint(prev))):
            for k in COUNTS:
                now, before = row.get("legacy_total_" + k), prev.get("legacy_total_" + k)
                if now is not None and before is not None and row.get(k) != now - before:
                    row[k] = now - before
                    changed = True
        kept.append(row)
    if changed:
        warnings.append({"id": digest("legacy_cross_source_reconciled", sid), "code": "legacy_cross_source_reconciled",
                         "session_id": sid, "source_id": legacy[0].get("source_id")})
    ids = {r["id"] for r in kept}
    return [r for r in rows if r.get("accounting_mode") != "codex_legacy_snapshot_delta" or r["id"] in ids]


def merge(*datasets: dict[str, Any]) -> dict[str, Any]:
    """Stable identities reconcile duplicate files; counts are never additive."""
    result = dataset()
    # The end of the session copy that supplied each merged title, not the merged session end.
    title_ends: dict[str, Any] = {}
    for kind in LISTS:
        records: dict[str, dict[str, Any]] = {}
        for data in datasets:
            for record in data.get(kind, []):
                key = record.get("id") or digest(kind, record)
                if key not in records:
                    records[key] = deepcopy(record)
                    if kind == "sessions":
                        title_ends[key] = record.get("end")
                    continue
                old = records[key]
                if kind == "contexts" and _measured(record) >= _measured(old):
                    # A later snapshot of the same context can add the capacity, occupancy or categories; take
                    # its measurements and derived values together (the later one wins a tie), keeping a stronger
                    # earlier route. A later copy with fewer measured fields never replaces a better one.
                    refreshed = deepcopy(record)
                    if attribution_rank(old) > attribution_rank(record):
                        refreshed.update({f: old[f] for f in ATTRIBUTION_FIELDS if f in old})
                    # Optional metadata the later copy lacks (a reported buffer, composition details) survives.
                    for field, value in old.items():
                        if (value is not None and refreshed.get(field) is None
                                and field not in CONTEXT_MEASUREMENT_FIELDS):
                            refreshed[field] = deepcopy(value)
                    records[key] = refreshed
                    continue
                if kind == "contexts":
                    # The kept copy still gains optional metadata (a reported buffer) only the other one has.
                    for field, value in record.items():
                        if (value is not None and old.get(field) is None
                                and field not in CONTEXT_MEASUREMENT_FIELDS and field not in ATTRIBUTION_FIELDS):
                            old[field] = deepcopy(value)
                if kind in ("usage", "contexts"):
                    # An unknown model collected before its turn context arrived must not block the resolved one.
                    resolves_unknown = (old.get("model") == "unknown" and record.get("model") not in (None, "unknown")
                                        and attribution_rank(record) >= attribution_rank(old))
                    if attribution_rank(record) > attribution_rank(old) or resolves_unknown or (
                            attribution_rank(record) == 2 and attribution_rank(old) == 2):
                        for field in ATTRIBUTION_FIELDS:
                            if field in record:
                                old[field] = record[field]
                if kind == "usage":
                    for field, value in record.items():
                        if isinstance(value, (int, float)) and not isinstance(value, bool):
                            prior = number(old.get(field))
                            old[field] = max(prior, value) if prior is not None else value
                        elif old.get(field) is None:
                            old[field] = value
                elif kind == "tools":
                    for field in ("argument_chars", "result_chars"):
                        old[field] = max(old.get(field) or 0, record.get(field) or 0)
                elif kind == "sources":
                    records[key] = deepcopy(record)
                elif kind == "sessions":
                    retitle = prefer_title(dict(old, end=title_ends.get(key, old.get("end"))), record)
                    starts = [v for v in (old.get("start"), record.get("start")) if v]
                    ends = [v for v in (old.get("end"), record.get("end")) if v]
                    old.update(start=min(starts) if starts else None, end=max(ends) if ends else None,
                               compactions=max(old.get("compactions") or 0, record.get("compactions") or 0))
                    merge_hierarchy(old, record)
                    if retitle:
                        old.update(title=record["title"], title_source=record.get("title_source"))
                        title_ends[key] = record.get("end")
        result[kind] = list(records.values())
    # Alternative accounting sources must reconcile across files AND ledger runs.
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for row in result["usage"]:
        groups[(row.get("agent"), row.get("session_id"))].append(row)
    reconciled = []
    for (agent, sid), rows in groups.items():
        if agent == "codex":
            rows = _reconcile_legacy_endpoints(rows, result["warnings"], sid)
            native = [r for r in rows if r.get("accounting_mode") == "codex_native_per_response"]
            legacy = [r for r in rows if r.get("accounting_mode") == "codex_legacy_snapshot_delta"]
            if native and legacy:
                first = min(native, key=lambda r: (r.get("native_total_input_tokens") or 0,
                                                   r.get("native_total_output_tokens") or 0,
                                                   r.get("timestamp") or ""))
                budget = {key: first.get("native_total_" + key) - first[key]
                          if first.get("native_total_" + key) is not None and first.get(key) is not None else None
                          for key in ("input_tokens", "output_tokens")}
                excluded = [r for r in legacy if not all(budget[key] is not None and
                            r.get("legacy_total_" + key) is not None and
                            r["legacy_total_" + key] <= budget[key] for key in budget)]
                if excluded:
                    ids = {r["id"] for r in excluded}
                    rows = [r for r in rows if r["id"] not in ids]
                    endpoints = [{key: r.get("legacy_total_" + key) for key in budget} for r in rows
                                 if r.get("accounting_mode") == "codex_legacy_snapshot_delta"] + [{key: 0 for key in budget}]
                    resolved = any(all(budget[key] is not None and endpoint[key] == budget[key] for key in budget) for endpoint in endpoints)
                    code = "native_legacy_overlap_reconciled" if resolved else "native_legacy_overlap_unresolved"
                    result["warnings"].append({"id": digest(code, sid),
                        "code": code, "session_id": sid,
                        "source_id": excluded[0].get("source_id")})
        if agent == "copilot":
            sql = [r for r in rows if r.get("accounting_mode") == "copilot_sql_request"]
            events = [r for r in rows if r.get("accounting_mode") == "copilot_jsonl_request"]
            if sql and events:
                prefer_sql, different = copilot_preference(sql, events)
                excluded = events if prefer_sql else sql
                excluded_ids = {r["id"] for r in excluded}
                rows = [r for r in rows if r["id"] not in excluded_ids]
                code = "sql_jsonl_discrepancy" if different else "copilot_alternative_source_reconciled"
                result["warnings"].append({"id": digest(code, sid), "code": code,
                    "source_id": excluded[0].get("source_id"), "session_id": sid})
        if agent == "agy":
            snapshots = [r for r in rows if r.get("accounting_mode") in ("agy_cumulative_delta", "agy_final_cumulative")]
            if snapshots:
                rows = [r for r in rows if r.get("accounting_mode") != "agy_done_step"]
                timed = [r for r in snapshots if r.get("cumulative_observed_at")]
                untimed = [r for r in snapshots if not r.get("cumulative_observed_at")]
                if untimed:
                    # A timeless aggregate cannot be added to a timed prefix.
                    chosen = deepcopy(untimed[0])
                    for field in COUNTS:
                        values = [r.get("cumulative_" + field, r.get(field)) for r in snapshots]
                        known = [v for v in values if number(v) is not None]
                        chosen[field] = max(known) if known else None
                    chosen["timestamp"] = None
                    snapshot_ids = {r["id"] for r in snapshots}
                    rows = [r for r in rows if r["id"] not in snapshot_ids] + [chosen]
                else:
                    previous = None
                    for row in sorted(timed, key=lambda r: r["cumulative_observed_at"]):
                        totals = {key: row.get("cumulative_" + key) for key in COUNTS}
                        delta = {key: (totals[key] - previous[key] if previous is not None and totals[key] is not None and previous[key] is not None
                                       else totals[key]) for key in COUNTS}
                        if any(v is not None and v < 0 for v in delta.values()):
                            delta = totals.copy()
                        row.update(delta)
                        row["timestamp"] = row["cumulative_observed_at"] if previous is not None else None
                        row["unit"] = "turn" if previous is not None else "session"
                        row["quality"] = "reconstructed"
                        previous = totals
        reconciled.extend(rows)
    result["usage"] = reconciled
    result["warnings"] = list({r["id"]: r for r in result["warnings"]}.values())
    return result


def load_rates(path: Path | None = None) -> dict[str, Any]:
    path = path or Path(__file__).resolve().parent.parent / "assets" / "pricing.json"
    card = json.loads(path.read_text(encoding="utf-8-sig"))
    if card.get("schema_version") != 1 or card.get("currency") != "USD" or not isinstance(card.get("models"), dict):
        raise ValueError("Unsupported pricing schema; expected version 1 and USD models")
    rate_fields = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
    for entry in card["models"].values():
        variants = entry if isinstance(entry, list) else [entry]
        if not variants or not all(isinstance(v, dict) for v in variants):
            raise ValueError("Each model needs a rate object or effective-date variants")
        for variant in variants:
            for field in rate_fields:
                if number(variant.get(field)) is None:
                    raise ValueError("Invalid nonnegative rate in pricing card")
            alternatives = [variant.get("alternate_rates", {})]
            tiers = variant.get("tiers", [])
            if not isinstance(tiers, list):
                raise ValueError("Price tiers must be a list")
            for tier in tiers:
                if not isinstance(tier, dict) or number(tier.get("above_input_tokens")) is None or not isinstance(tier.get("rates"), dict):
                    raise ValueError("Invalid request prompt tier")
                alternatives.append(tier["rates"])
            for override in alternatives:
                if not isinstance(override, dict) or any(key not in rate_fields or number(value) is None for key, value in override.items()):
                    raise ValueError("Invalid alternate token rates")
            for field in ("fast_multiplier", "ultrafast_multiplier"):
                if variant.get(field) is not None and (number(variant[field]) is None or variant[field] <= 0):
                    raise ValueError("Invalid speed multiplier")
            for field in ("effective_from", "effective_until"):
                if variant.get(field):
                    try:
                        parsed = datetime.fromisoformat(variant[field].replace("Z", "+00:00"))
                    except (ValueError, TypeError, AttributeError) as exc:
                        raise ValueError("Invalid effective date in pricing card") from exc
                    variant[field] = timestamp(parsed.replace(tzinfo=timezone.utc).isoformat() if parsed.tzinfo is None else parsed.isoformat())
    aliases = card.get("aliases", {})
    if not isinstance(aliases, dict) or any(not isinstance(k, str) or v not in card["models"] for k, v in aliases.items()):
        raise ValueError("Price aliases must target explicit model entries")
    return card


def price(row: dict[str, Any], card: dict[str, Any]) -> dict[str, Any]:
    """Ranges cover missing cache allocations/TTL/tier; never price totals."""
    result = {"cost_lower_usd": None, "cost_upper_usd": None, "price_status": "unpriced", "price_notes": []}
    model = card.get("aliases", {}).get(row.get("model"), row.get("model"))
    entry = card["models"].get(model)
    if entry is None:
        result["price_notes"] = ["unknown_model"]
        return result
    variants = entry if isinstance(entry, list) else [entry]
    when = row.get("timestamp")
    variants = [v for v in variants if (not v.get("effective_from") or when and when >= v["effective_from"])
                and (not v.get("effective_until") or when and when < v["effective_until"])]
    if not variants:
        result["price_notes"] = ["no_effective_rate"]
        return result
    inp, out = number(row.get("input_tokens")), number(row.get("output_tokens"))
    read, write = number(row.get("cache_read_tokens")), number(row.get("cache_write_tokens"))
    reasoning = number(row.get("reasoning_tokens"))
    if inp is None or out is None:
        result["price_notes"] = ["missing_usage"]
        return result
    if (read or 0) + (write or 0) > inp or reasoning is not None and reasoning > out:
        result["price_notes"] = ["invalid_token_subsets"]
        return result
    costs: list[Decimal] = []
    notes: set[str] = set()
    if attribution_rank(row) == 0:
        notes.add("reported_model_unverified")
    for base in variants:
        provider = row.get("provider")
        if provider:
            provider = {"z.ai": "zai", "z-ai": "zai"}.get(provider.lower(), provider.lower())
        if provider and provider != base.get("provider"):
            return {**result, "price_notes": ["provider_model_mismatch"]}
        options = [base]
        for tier in base.get("tiers", []):
            if row.get("unit", "request") != "request":
                options.append({**base, **tier["rates"]})
                notes.add("aggregate_prompt_tier_range")
            elif inp > tier["above_input_tokens"]:
                options = [{**base, **tier["rates"]}]
        if base.get("alternate_rates"):
            options.append({**base, **base["alternate_rates"]})
            notes.add("prompt_tier_range")
        for rate in options:
            multiplier = Decimal(1)
            speed = (row.get("speed") or row.get("service_tier") or "standard").lower()
            if speed in ("fast", "priority", "ultrafast"):
                factor = rate.get("ultrafast_multiplier" if speed == "ultrafast" else "fast_multiplier")
                if factor is None:
                    return {**result, "price_notes": ["unknown_speed_rate"]}
                multiplier *= Decimal(str(factor))
            elif speed not in ("standard", "default", "auto", "normal"):
                return {**result, "price_notes": ["unsupported_service_tier"]}
            geo = row.get("inference_geo")
            if geo == "us" and rate.get("provider") == "anthropic":
                multiplier *= Decimal("1.1")
            elif geo not in (None, "global", "us") and rate.get("provider") in ("anthropic", "openai"):
                notes.add("geography_rate_not_established")
                return {**result, "price_notes": sorted(notes)}
            rates = {k: Decimal(str(rate[k])) for k in ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")}
            for key in ("cache_write_5m", "cache_write_1h"):
                if not rates[key]:
                    rates[key] = rates["input"]
            fixed = Decimal(str(read or 0)) * rates["cache_read"] + Decimal(str(out)) * rates["output"]
            w5, w1 = number(row.get("cache_write_5m_tokens")), number(row.get("cache_write_1h_tokens"))
            known5, known1 = w5 or 0, w1 or 0
            if known5 + known1 > (write or 0):
                return {**result, "price_notes": ["invalid_cache_ttl_split"]}
            fixed += Decimal(str(known5)) * rates["cache_write_5m"] + Decimal(str(known1)) * rates["cache_write_1h"]
            remaining_write = (write or 0) - known5 - known1
            write_prices = [rates["cache_write_5m"], rates["cache_write_1h"]]
            # Models without an independent cache-write price charge their ordinary input rate.
            write_prices = [x if x else rates["input"] for x in write_prices]
            if remaining_write:
                notes.add("cache_ttl_range")
            remaining_input = inp - (read or 0) - (write or 0)
            possible = [rates["input"]]
            if read is None:
                possible.append(rates["cache_read"])
                notes.add("cache_read_not_reported")
            if write is None:
                possible.extend(write_prices)
                notes.add("cache_write_not_reported")
            for choose in (min, max):
                weighted = fixed + Decimal(str(remaining_write)) * choose(write_prices)
                weighted += Decimal(str(remaining_input)) * choose(possible)
                costs.append(weighted * multiplier / Decimal(1_000_000))
        if not base.get("effective_from"):
            notes.add("reference_rates_not_historical_invoice")
    lo, hi = float(min(costs)), float(max(costs))
    return {"cost_lower_usd": lo, "cost_upper_usd": hi,
            "price_status": "priced" if lo == hi else "range", "price_notes": sorted(notes)}


def stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def calls(row):
        value = number(row.get("request_count"))
        return value if value is not None else 1
    # A counter no record reports stays unknown instead of 0; a partial sum is a lower bound (see missing_fields).
    result: dict[str, Any] = {key: None if rows and all(row.get(key) is None for row in rows)
                              else sum(row.get(key) or 0 for row in rows) for key in COUNTS}
    result.update(requests=sum(calls(row) for row in rows),
                  sessions=len({(r.get("agent"), r.get("session_id")) for r in rows}),
                  total_tokens=None if result["input_tokens"] is None and result["output_tokens"] is None
                  else (result["input_tokens"] or 0) + (result["output_tokens"] or 0),
                  cost_lower_usd=sum(r.get("cost_lower_usd") or 0 for r in rows),
                  cost_upper_usd=sum(r.get("cost_upper_usd") or 0 for r in rows),
                  priced_requests=sum(calls(r) for r in rows if r.get("price_status") != "unpriced"),
                  unpriced_requests=sum(calls(r) for r in rows if r.get("price_status") == "unpriced"),
                  missing_usage_requests=sum(calls(r) for r in rows
                                            if r.get("input_tokens") is None or r.get("output_tokens") is None))
    # Only records that report both counters say anything about the cache-hit rate.
    covered = [r for r in rows if r.get("input_tokens") is not None and r.get("cache_read_tokens") is not None]
    covered_input = sum(r["input_tokens"] for r in covered)
    result["cache_hit_percent"] = 100 * sum(r["cache_read_tokens"] for r in covered) / covered_input if covered_input else None
    result["unknown_request_count_observations"] = sum(r.get("request_count") is None for r in rows)
    result["count_quality"] = "known lower bound" if result["missing_usage_requests"] or result["unknown_request_count_observations"] else "reported/reconstructed"
    result["missing_fields"] = {key: sum(row.get(key) is None for row in rows) for key in COUNTS}
    return result


def _bound(value: str | None, tz: timezone | ZoneInfo) -> str | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return timestamp(dt.replace(tzinfo=tz).isoformat() if dt.tzinfo is None else dt.isoformat())


def _groups(rows: list[dict[str, Any]], key) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[key(row)].append(row)
    return [{"label": label, **stats(items)} for label, items in sorted(grouped.items())]


def quota_analysis(quotas: list[dict[str, Any]], requests: list[dict[str, Any]], complete: bool = False) -> list[dict[str, Any]]:
    grouped: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for quota in quotas:
        grouped[(quota.get("agent"), quota.get("account"), quota.get("bucket"), quota.get("resets_at"),
                 quota.get("window_minutes"), quota.get("provider"))].append(quota)
    result = []
    for (agent, account, bucket, reset, duration, provider), rows in grouped.items():
        rows = sorted(rows, key=lambda q: q.get("observed_at") or "")
        item = {"agent": agent, "account": account, "bucket": bucket, "resets_at": reset, "provider": provider,
                "window_minutes": duration, "samples": len(rows), "status": "unavailable",
                "tokens_per_point": None, "cost_per_point": None}
        reason = "Declare complete device/cloud coverage to attempt empirical calibration."
        if complete:
            reason = "Need five compatible observations spanning five percentage points in one reset period."
            valid = [r for r in rows if number(r.get("used_percent")) is not None and r.get("observed_at")]
            if len(valid) >= 5 and reset and valid[-1]["observed_at"] < reset:
                percentages = [r["used_percent"] for r in valid]
                if any(b < a for a, b in zip(percentages, percentages[1:])):
                    reason = "Quota decreased; reset/aging intervals cannot be calibrated."
                elif percentages[-1] - percentages[0] >= 5:
                    relevant = [r for r in requests if r.get("agent") == agent and r.get("account", "local") == account
                                and r.get("timestamp") and valid[0]["observed_at"] < r["timestamp"] <= valid[-1]["observed_at"]]
                    mix = {(r.get("model"), r.get("speed"), r.get("service_tier"), r.get("provider")) for r in relevant}
                    routes = {r.get("provider") for r in relevant if r.get("provider")}
                    if duration:
                        start = datetime.fromisoformat(valid[0]["observed_at"].replace("Z", "+00:00")) - timedelta(minutes=duration)
                        end = datetime.fromisoformat(valid[-1]["observed_at"].replace("Z", "+00:00")) - timedelta(minutes=duration)
                        aging = any(r.get("agent") == agent and r.get("timestamp") and
                                    timestamp(start.isoformat()) < r["timestamp"] <= timestamp(end.isoformat()) for r in requests)
                    else:
                        aging = True
                    # A provider-tagged quota needs every request confirmed on that route: an unmapped request
                    # may have gone through a proxy such as Z.ai and says nothing about this provider's quota.
                    unconfirmed = provider is not None and any(r.get("provider") != provider for r in relevant)
                    if (routes and routes != {provider}) or unconfirmed:
                        reason = "Quota provider is unknown or differs from the confirmed serving route."
                    elif len(mix) != 1 or not relevant or aging or any(r.get("input_tokens") is None or r.get("output_tokens") is None for r in relevant):
                        reason = "Mixed models/speeds, aging usage or incomplete measurements prevent calibration."
                    else:
                        span = percentages[-1] - percentages[0]
                        total = stats(relevant)
                        item.update(status="experimental", tokens_per_point=total["total_tokens"] / span,
                                    cost_per_point=(total["cost_lower_usd"] / span if not total["unpriced_requests"] else None),
                                    observed_percent_span=span)
                        reason = "Empirical interval ratio; provider weighting is unknown and this is not a token allowance."
        result.append({**item, "reason": reason})
    return result


def build_report(data: dict[str, Any], card: dict[str, Any], *, since: str | None = None,
                 until: str | None = None, tz_name: str = "UTC", session_id: str | None = None,
                 compare_since: str | None = None, compare_until: str | None = None,
                 share: bool = False, complete_coverage: bool = False,
                 task_map: dict[str, str] | None = None, now: str | None = None,
                 command: str | None = None, source_roots: list[dict[str, str]] | None = None) -> dict[str, Any]:
    try:
        tz = timezone.utc if tz_name == "UTC" else ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("Timezone unavailable; use UTC or install a timezone database") from exc
    start, end = _bound(since, tz), _bound(until, tz)
    if start and end and start >= end:
        raise ValueError("The start must be earlier than the exclusive end")
    data = merge(data)
    _align_branch_rows(data)
    all_rows = [{**row, **price(row, card)} for row in data["usage"]]
    # A session report covers the selected session and every subagent below it, however deep the spawn chain.
    tree_ids = _descendants(data, session_id) if session_id else set()
    def session_scope(row):
        return (not session_id or (row.get("agent"), row.get("session_id")) in tree_ids
                or (row.get("agent"), row.get("parent_session_id")) in tree_ids)
    def in_scope(row, time_key="timestamp", account_scope=False):
        if not account_scope and not session_scope(row):
            return False
        when = row.get(time_key)
        return not (start and (not when or when < start) or end and (not when or when >= end))
    rows = [r for r in all_rows if in_scope(r)]
    selected_source_ids = {r.get("source_id") for r in all_rows + data["contexts"] + data["tools"] if session_scope(r)}
    selected_source_ids.update(s.get("id") for s in data["sources"] if session_scope(s))
    selected_warnings = [w for w in data["warnings"] if not session_id or
                         w.get("source_id") in selected_source_ids or w.get("session_id") == session_id]
    for row in rows:
        row["task"] = safe_name((task_map or {}).get(row.get("session_id"),
                                (task_map or {}).get(row.get("parent_session_id"), "unclassified")))
    def date_key(row, length):
        when = row.get("timestamp")
        return datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(tz).isoformat()[:length] if when else "undated"
    tools = [r for r in data["tools"] if in_scope(r)]
    # Tool sizes use the same character estimate as the context, with each session's own model.
    session_models: dict[tuple, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in all_rows:
        session_models[(r.get("agent"), r.get("session_id"))][r.get("model") or "unknown"] += 1
    def tool_model(row):
        counts = session_models.get((row.get("agent"), row.get("session_id")))
        return max(counts, key=counts.get) if counts else None
    contexts_by_session = {}
    for context in data["contexts"]:
        if not in_scope(context, "observed_at"):
            continue
        key = (context.get("agent"), context.get("session_id"))
        prior = contexts_by_session.get(key)
        if prior is None or (context.get("observed_at") or "") >= (prior.get("observed_at") or ""):
            contexts_by_session[key] = context
    contexts = list(contexts_by_session.values())
    # A loaded skill's text, measured in the latest context of each session in scope. Each size is matched to that
    # session's own Skill invocations first: a bare name (deploy) joins a plugin skill (plugin-a:deploy) only when
    # exactly one invoked skill in the session has that short name; an ambiguous size stays unattributed, and a
    # size without a short-name match keeps its own name, which only an identically named skill row receives.
    session_skills: dict[tuple, set[str]] = defaultdict(set)
    for row in tools:
        if row.get("kind") == "skill":
            session_skills[(row.get("agent"), row.get("session_id"))].add(row.get("name", "unknown"))
    loaded_skills: dict[tuple, int] = defaultdict(int)
    # Each size converts with its own session's model before sizes from several sessions are summed.
    loaded_tokens: dict[tuple, int] = defaultdict(int)
    # The same sizes per session, for the Session view of one session tree.
    loaded_by_session: dict[tuple, list[int]] = defaultdict(lambda: [0, 0])
    for context in contexts:
        invoked = session_skills.get((context.get("agent"), context.get("session_id")), set())
        for item in context.get("loaded_skill_sizes") or []:
            if isinstance(item, dict) and isinstance(item.get("name"), str) and number(item.get("characters")) is not None:
                name = item["name"]
                if name not in invoked:
                    matches = [n for n in invoked if str(n).rsplit(":", 1)[-1] == name]
                    name = matches[0] if len(matches) == 1 else None if matches else name
                if name is not None:
                    loaded_skills[(context.get("agent"), name)] += item["characters"]
                    size = estimate_tokens(item["characters"], context["model"] if context.get("model") not in (None, "unknown")
                                           else tool_model(context))
                    loaded_tokens[(context.get("agent"), name)] += size
                    own = loaded_by_session[(context.get("agent"), context.get("session_id"), name)]
                    own[0] += item["characters"]
                    own[1] += size
    ranked: dict[str, list[dict[str, Any]]] = {"tools": [], "skills": []}
    for kind in ("tool", "skill"):
        grouped: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
        for row in tools:
            if row.get("kind", "tool") == kind:
                grouped[(row.get("agent"), row.get("name", "unknown"))].append(row)
        for (agent, name), items in grouped.items():
            def total(field):
                known = [i[field] for i in items if i.get(field) is not None]
                return sum(known) if known else None
            args, results = total("argument_chars"), total("result_chars")
            sized = [i for i in items if i.get("argument_chars") is not None or i.get("result_chars") is not None]
            tokens = sum(estimate_tokens((i.get("argument_chars") or 0) + (i.get("result_chars") or 0), tool_model(i))
                         for i in sized) if sized else None
            entry = {"agent": agent, "name": name, "calls": len(items), "argument_chars": args, "result_chars": results,
                     "estimated_tokens": tokens, "quality": "estimated visible content; not causal cost"}
            if kind == "skill":
                # Claude Code injects a skill's text separately from the Skill tool's short acknowledgement.
                loaded = loaded_skills.get((agent, name))
                entry["loaded_chars"] = loaded
                if loaded is not None:
                    entry["estimated_tokens"] = (tokens or 0) + loaded_tokens[(agent, name)]
                    entry["quality"] = "loaded skill text in the latest context plus visible tool content; not causal cost"
            ranked["skills" if kind == "skill" else "tools"].append(entry)
    for values in ranked.values():
        values.sort(key=lambda r: r["estimated_tokens"] or 0, reverse=True)
    tools_by_session = _tools_by_session(tools, tool_model, loaded_by_session)
    titles = {(s.get("agent"), s.get("session_id")): s["title"] for s in data["sessions"] if s.get("title")}
    for context in contexts:
        context["title"] = titles.get((context.get("agent"), context.get("session_id")))
    quotas = [q for q in data["quotas"] if in_scope(q, "observed_at", account_scope=True)]
    summary = stats(rows)
    summary["unverified_model_requests"] = sum(r.get("request_count") if r.get("request_count") is not None else 1
                                               for r in rows if attribution_rank(r) == 0)
    # A selected source that could not be read is a gap; an empty one (no_eligible_sources) is not.
    gap_codes = {"fork_baseline_unknown", "native_legacy_overlap_unresolved", "source_unreadable",
                 "malformed_or_partial_line", "malformed_json", "explicit_export_required",
                 "missing_request_identity", "unsupported_usage_schema", "checkpoint_exceeds_requests",
                 "unsupported_sql_schema", "grok_turn_usage_unavailable", "counter_reset_unknown_baseline",
                 "sql_jsonl_discrepancy", "sql_snapshot_unreadable", "missing_request_id_message_fallback",
                 "grok_aggregate_unavailable_without_turns", "agy_aggregate_time_unavailable"}
    summary["accounting_gap_observations"] = sum(w.get("code") in gap_codes for w in selected_warnings)
    if summary["accounting_gap_observations"]:
        summary["count_quality"] = "known lower bound"
    # Sessions in the report are those with usage in scope; a session report also counts every session it observed
    # the context of. A dated period never adopts an undated session, and sessions without usage are named as a gap
    # instead of being counted.
    active = {(r.get("agent"), r.get("session_id")) for r in rows}
    observed = {(c.get("agent"), c.get("session_id")) for c in contexts} if session_id else set()
    candidates = {(s.get("agent"), s.get("session_id")) for s in data["sessions"]
                  if session_scope(s) and (not (start or end) or s.get("start") or s.get("end"))
                  and (not start or not s.get("end") or s["end"] >= start)
                  and (not end or not s.get("start") or s["start"] < end)}
    scope_sessions = active | observed | (candidates if session_id and not (start or end) else set())
    idle = (candidates | {(c.get("agent"), c.get("session_id")) for c in contexts}) - scope_sessions
    summary["sessions"] = len(scope_sessions)
    comparison = None
    if compare_since or compare_until:
        a, b = _bound(compare_since, tz), _bound(compare_until, tz)
        previous = stats([r for r in all_rows if r.get("timestamp") and (not a or r["timestamp"] >= a)
                          and (not b or r["timestamp"] < b) and session_scope(r)])
        comparison = {"previous": previous, "since": a, "until": b,
                      "token_delta_percent": (100 * (summary["total_tokens"] / previous["total_tokens"] - 1)
                                              if previous["total_tokens"] and summary["total_tokens"] is not None else None),
                      "cost_delta_percent": (100 * (summary["cost_lower_usd"] / previous["cost_lower_usd"] - 1)
                                             if previous["cost_lower_usd"] else None)}
    insights = []
    if summary["unverified_model_requests"]:
        insights.append({"title": "Confirm historical model routes", "evidence": f'{plural(summary["unverified_model_requests"], "request uses", "requests use")} reported model labels without confirmed provider attribution.',
                         "action": "If GLM or another proxy served an Opus-labeled session, supply a confirmed attribution map before interpreting its API-equivalent cost."})
    if ranked["tools"]:
        top = ranked["tools"][0]
        insights.append({"title": "Largest observed tool content", "evidence": f'{top["name"]}: {format(top["result_chars"], ",") if top["result_chars"] is not None else "unknown"} result characters across {plural(top["calls"], "call")}.',
                         "action": "Narrow repeated reads or bound result sizes. This measures visible text, not the tool's full causal token cost."})
    if summary["unpriced_requests"]:
        insights.append({"title": "Pricing coverage is incomplete", "evidence": f'{plural(summary["unpriced_requests"], "request has", "requests have")} unknown models or billing dimensions.',
                         "action": "Supply a verified rate card or retain these requests as unpriced; the displayed cost covers only priced work."})
    if any(c.get("compactions", 0) for c in contexts):
        insights.append({"title": "Compaction affects context interpretation", "evidence": f'{plural(sum(c.get("compactions", 0) for c in contexts), "recorded compaction")} in selected sessions.',
                         "action": "Use the latest measured request and retained-history estimates; lifetime usage is a separate total."})
    if any(c.get("unattributed_tokens") is not None and c["unattributed_tokens"] < 0 for c in contexts):
        insights.append({"title": "Visible estimate exceeds its measured anchor", "evidence": "At least one context estimate has a negative residual.",
                         "action": "Treat composition as uncertain: pruning, serialization and the heuristic can differ. Categories were not rescaled."})
    generated = timestamp(now) or timestamp(datetime.now(timezone.utc).isoformat())
    attribution = _groups(rows, lambda r: " | ".join((str(r.get("agent")), str(r.get("provider") or "unverified provider"),
                          str(r.get("reported_model") or r.get("model") or "unknown"),
                          str(r.get("model") or "unknown"), str(r.get("model_attribution") or "reported"))))
    for group in attribution:
        group["agent"], group["provider"], group["reported_model"], group["model"], group["model_attribution"] = group["label"].split(" | ")
    rolling = {}
    for label, hours in (("five_hour", 5), ("seven_day", 168)):
        bound = timestamp((datetime.fromisoformat(generated.replace("Z", "+00:00")) - timedelta(hours=hours)).isoformat())
        rolling[label] = stats([r for r in all_rows if r.get("timestamp") and bound <= r["timestamp"] <= generated
                                and session_scope(r)])
    session_records = {(s.get("agent"), s.get("session_id")): s for s in data["sessions"]}
    session_groups = _groups(rows, lambda r: str(r.get("agent")) + ":" + str(r.get("session_id")))
    for group in session_groups:
        items = [r for r in rows if str(r.get("agent")) + ":" + str(r.get("session_id")) == group["label"]]
        group["agent"] = items[0].get("agent")
        group["session_id"] = items[0].get("session_id")
        group["title"] = titles.get((group["agent"], group["session_id"]))
        models = {r.get("model") or "unknown" for r in items}
        group["model"] = next(iter(models)) if len(models) == 1 else "mixed models"
        group.update(_hierarchy(session_records.get((group["agent"], group["session_id"]), {}), items, titles, group["agent"]))
    report = {"schema_version": 1, "generated_at": generated, "mode": "session" if session_id else "usage",
              "scope": {"since": start, "until": end, "timezone": tz_name, "session_id": session_id, "share": share,
                        "session_title": next((t for (_, sid), t in sorted(titles.items(), key=lambda item: str(item[0][0]))
                                               if session_id and sid == session_id), None)},
              "summary": summary, "requests": rows, "daily": _groups(rows, lambda r: date_key(r, 10)),
              "monthly": _groups(rows, lambda r: date_key(r, 7)), "models": _groups(rows, lambda r: r.get("model") or "unknown"),
              "sessions": session_groups,
              "tasks": _groups(rows, lambda r: r["task"]), **ranked, "contexts": contexts, "quotas": quotas,
              "attribution": attribution,
              "quota_estimates": quota_analysis(quotas, all_rows, complete_coverage), "local_rolling_usage": rolling,
              "coverage": [s for s in data["sources"] if not session_id or s.get("id") in selected_source_ids], "warnings": selected_warnings, "insights": insights,
              "comparison": comparison, "undated_requests_excluded": sum(not r.get("timestamp") for r in all_rows if session_scope(r)) if start or end else 0,
              "pricing": {**{key: card.get(key) for key in ("version", "verified_at", "sources", "historical_policy")},
                          "currency": card.get("currency"),
                          "rates": {model: deepcopy(card["models"][model]) for model in
                                    {card.get("aliases", {}).get(r.get("model"), r.get("model")) for r in all_rows}
                                    if model in card["models"]},
                          "aliases": {key: value for key, value in card.get("aliases", {}).items()
                                      if any(r.get("model") == key for r in all_rows)}},
              "methodology": ["Historical totals include measured/reconstructed request counters only; no character estimates.",
                              "Accounting-gap warnings cover selected source history and can extend outside the report period.",
                              "Context categories estimate visible text. Claude Code request logs supply the exact system prompt, tool definitions and injected messages of the anchored request; elsewhere hidden schemas, prompts and multimodal content are unknown.",
                              ESTIMATION_NOTE,
                              "Local rolling usage is distinct from provider-defined quotas and can omit other devices/cloud work.",
                              "API-equivalent cost uses per-request reference rates, excludes unrecorded tool fees and is not a subscription bill."]}
    report["methodology"].append("Harness labels can hide proxy routes. Reported/unverified models are reference comparisons; use an explicit attribution map for GLM or other routed sessions. Known provider mismatches are unpriced.")
    report["methodology"].append("Subagents are grouped under the session that started them. A branch (fork) names the session it copied history from; the copied requests are counted only in that ancestor.")
    report["tools_by_session"] = tools_by_session
    roles = {key: _hierarchy(session_records.get(key, {}), [r for r in rows if (r.get("agent"), r.get("session_id")) == key],
                             titles, key[0])["role"] for key in scope_sessions}
    # Context observations carry their session's hierarchy too: a branch whose requests were all copied has no usage row.
    for context in contexts:
        key = (context.get("agent"), context.get("session_id"))
        if key in roles:
            info = _hierarchy(session_records.get(key, {}), [], titles, key[0])
            context.update(role=roles[key], ancestor_session_id=info["ancestor_session_id"],
                           ancestor_title=info["ancestor_title"])
    report["data_used"] = data_used(report, data, command=command or ("session" if session_id else "usage"), roles=roles,
                                    session_records=session_records, tz=tz, source_roots=source_roots,
                                    idle_sessions=len(idle))
    report["next_prompts"] = next_prompts(report, roles)
    return pseudonymize(report) if share else report


AGENT_NAMES = {"codex": "Codex", "claude": "Claude Code", "copilot": "GitHub Copilot CLI", "grok": "Grok Build",
               "agy": "Antigravity"}
# Warning codes that mean input was read but deliberately not counted, in plain words for the data-used panel.
EXCLUDED_REASONS = {
    "malformed_or_partial_line": "Malformed or partial lines",
    "malformed_json": "Malformed JSON files",
    "source_unreadable": "Unreadable source files",
    "missing_request_identity": "Usage rows without a request identity",
    "inherited_legacy_snapshot_excluded": "Usage snapshots copied from another session",
    "inherited_native_record_excluded": "Usage records copied from another thread",
    "fork_baseline_unknown": "Fork snapshots without a known starting point",
    "counter_reset_unknown_baseline": "Counter resets without a known starting point",
    "native_legacy_overlap_unresolved": "Older snapshots overlapping newer usage records",
    "unsupported_usage_schema": "Rows in an unsupported usage format",
    "unsupported_sql_schema": "Databases in an unsupported format",
}


def _hierarchy(record: dict[str, Any], items: list[dict[str, Any]], titles: dict[tuple, str], agent: object) -> dict[str, Any]:
    """Role and labels of one session: a recorded parent makes a subagent, a recorded ancestor a branch."""
    parent = record.get("parent_session_id") or next((r["parent_session_id"] for r in items if r.get("parent_session_id")), None)
    ancestor = None if parent else record.get("ancestor_session_id")
    return {"parent_session_id": parent, "role": "subagent" if parent else "branch" if ancestor else "main",
            "description": record.get("description"), "agent_type": record.get("agent_type"),
            "subagent_model": record.get("subagent_model"), "ancestor_session_id": ancestor,
            "ancestor_title": titles.get((agent, ancestor)) if ancestor else None}


def _align_branch_rows(data: dict[str, Any]) -> None:
    """Rows of a recorded branch carry no parent. Ledger rows written before branches were recorded keep the ancestor
    as the parent of a fork, which would roll a branch into the session it copied history from."""
    branches = {(s.get("agent"), s.get("session_id")) for s in data["sessions"] if s.get("role") == "branch"}
    if not branches:
        return
    for kind in ("usage", "contexts"):
        data[kind] = [{**row, "parent_session_id": None}
                      if (row.get("agent"), row.get("session_id")) in branches and row.get("parent_session_id") is not None
                      else row for row in data[kind]]


def _descendants(data: dict[str, Any], session_id: str) -> set[tuple[Any, str]]:
    """The selected session and every subagent below it, following recorded parents within the same agent; a parent
    cycle cannot loop. IDs are paired with the agent, so a same-named session of another agent stays apart."""
    children: dict[tuple[Any, str], set[tuple[Any, str]]] = defaultdict(set)
    rows = data["sessions"] + data["usage"] + data["contexts"]
    for row in rows:
        if row.get("parent_session_id") and row.get("session_id"):
            children[(row.get("agent"), row["parent_session_id"])].add((row.get("agent"), row["session_id"]))
    seen: set[tuple[Any, str]] = {(row.get("agent"), session_id) for row in rows if row.get("session_id") == session_id}
    stack = list(seen)
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in seen:
                seen.add(child)
                stack.append(child)
    return seen


def _tools_by_session(tools: list[dict[str, Any]], tool_model, loaded: dict[tuple, list[int]]) -> list[dict[str, Any]]:
    """Tool and skill rows per session, so a Session view never shows period-wide contributors."""
    grouped: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for row in tools:
        grouped[(row.get("agent"), row.get("session_id"), row.get("kind", "tool"), row.get("name", "unknown"))].append(row)
    result = []
    for (agent, sid, kind, name), items in sorted(grouped.items(), key=lambda item: tuple(str(x) for x in item[0])):
        def total(field):
            known = [i[field] for i in items if i.get(field) is not None]
            return sum(known) if known else None
        sized = [i for i in items if i.get("argument_chars") is not None or i.get("result_chars") is not None]
        tokens = sum(estimate_tokens((i.get("argument_chars") or 0) + (i.get("result_chars") or 0), tool_model(i))
                     for i in sized) if sized else None
        entry = {"agent": agent, "session_id": sid, "kind": "skill" if kind == "skill" else "tool", "name": name,
                 "calls": len(items), "argument_chars": total("argument_chars"), "result_chars": total("result_chars"),
                 "estimated_tokens": tokens}
        if kind == "skill":
            size = loaded.get((agent, sid, name))
            entry["loaded_chars"] = size[0] if size else None
            if size:
                entry["estimated_tokens"] = (tokens or 0) + size[1]
        result.append(entry)
    return result


def _agent_list(agents: list[str]) -> str:
    names = [AGENT_NAMES.get(a, str(a)) for a in agents]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else "agent"


def _local_day(value: str | None, tz, exclusive: bool = False) -> str | None:
    if not value:
        return None
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if exclusive:
        moment -= timedelta(microseconds=1)
    return moment.astimezone(tz).date().isoformat()


def data_used(report: dict[str, Any], data: dict[str, Any], *, command: str, roles: dict[tuple, str],
              session_records: dict[tuple, dict[str, Any]], tz, source_roots: list[dict[str, str]] | None,
              idle_sessions: int = 0) -> dict[str, Any]:
    """What the report was built from, in plain words: scope, sources, counts, exclusions and known gaps."""
    scope, summary = report["scope"], report["summary"]
    coverage = report["coverage"]
    order = list(AGENT_NAMES)
    # Every agent whose sources were read, with or without usage: the scope sentence names only those with usage.
    agents = sorted({agent for agent, _ in roles if agent} | {s.get("agent") for s in coverage if s.get("agent") in AGENT_NAMES},
                    key=lambda a: (order.index(a) if a in order else len(order), str(a)))
    counts = {role: sum(1 for value in roles.values() if value == role) for role in ROLES}
    session_id = scope.get("session_id")
    if session_id:
        main = next(((a, s) for a, s in roles if s == session_id), (agents[0] if agents else None, session_id))
        # A report for one subagent counts the subagents below it, never the selected session itself.
        subagents = sum(1 for key, role in roles.items() if role == "subagent" and key != main)
        text = f"One {AGENT_NAMES.get(main[0], 'agent')} session" + (f" and its {plural(subagents, 'subagent')}" if subagents else "")
        if roles.get(main) == "branch":
            text += ", branched from another session whose usage is not included"
    else:
        # Name only agents with usage in the period; an agent read without any is a known gap below.
        used = [a for a in agents if any(r.get("agent") == a for r in report["requests"])]
        idle_agents = [a for a in agents if a not in used] if report["requests"] else []
        text = f"All {_agent_list(used or agents)} sessions" if agents else "No sessions"
        first, last = _local_day(scope.get("since"), tz), _local_day(scope.get("until"), tz, exclusive=True)
        days = sorted(r["timestamp"] for r in report["requests"] if r.get("timestamp"))
        if first or last:
            text += f", {first or 'the first record'} to {last or 'the latest record'}"
        elif days:
            text += f" in the collected history, {_local_day(days[0], tz)} to {_local_day(days[-1], tz)}"
        else:
            text += " in the collected history"
    if command == "demo":
        text = "Synthetic demo data: " + text[0].lower() + text[1:]
    warnings = report["warnings"]
    codes: dict[str, int] = defaultdict(int)
    for warning in warnings:
        codes[str(warning.get("code"))] += 1
    excluded = [{"reason": reason, "count": codes[code]} for code, reason in EXCLUDED_REASONS.items() if codes.get(code)]
    copied = sum(number(session_records.get(key, {}).get("inherited_requests_excluded")) or 0
                 for key, role in roles.items() if role == "branch")
    if copied:
        excluded.append({"reason": "Requests a branch copied from its ancestor session (counted once, in the ancestor)", "count": copied})
    if report.get("undated_requests_excluded"):
        excluded.append({"reason": "Requests without a timestamp, outside any date range", "count": report["undated_requests_excluded"]})
    gaps = ["Other devices, cloud or web runs and deleted histories are not included unless their data was collected or imported."]
    if session_id:
        gaps.append("Other sessions in the same period are not included. Ask for a period report to compare.")
    if not session_id:
        for agent in idle_agents:
            gaps.append(f"{AGENT_NAMES.get(agent, agent)} sources were read but have no usage in this period.")
    orphans = sum(1 for key, role in roles.items() if role == "branch"
                  and (key[0], session_records.get(key, {}).get("ancestor_session_id")) not in roles)
    if orphans:
        gaps.append(f"{plural(orphans, 'branched session')} copied history from an ancestor session that is not in this report; "
                    "that ancestor's usage is not added here.")
    if idle_sessions:
        gaps.append(f"{plural(idle_sessions, 'session')} in this period recorded no usage and "
                    f"{'is' if idle_sessions == 1 else 'are'} not counted.")
    agent_of = {s.get("id"): s.get("agent") for s in coverage}
    missing: dict[str, int] = defaultdict(int)
    for warning in warnings:
        if warning.get("code") in ("no_eligible_sources", "explicit_export_required"):
            missing[str(agent_of.get(warning.get("source_id")))] += 1
    for agent, count in sorted(missing.items()):
        gaps.append(f"No usage files were found at {plural(count, 'source root')} for {AGENT_NAMES.get(agent, agent)}.")
    if summary.get("accounting_gap_observations"):
        gaps.append(f"{plural(summary['accounting_gap_observations'], 'accounting-gap observation')} in the selected sources: "
                    "totals are known lower bounds.")
    if summary.get("unpriced_requests"):
        gaps.append(f"{plural(summary['unpriced_requests'], 'request')} use models without a rate card and are not priced.")
    def total(field):
        known = [number(s.get(field)) for s in coverage if number(s.get(field)) is not None]
        return sum(known) if known else None
    return {"scope_text": text, "command": command, "agents": agents,
            "source_roots": None if scope.get("share") else source_roots,
            "sessions_included": counts, "files_seen": total("files_seen"), "files_parsed": total("files_parsed"),
            "rows_seen": total("rows_seen"), "malformed_rows": total("malformed_rows"),
            "excluded": excluded, "known_gaps": gaps}


def next_prompts(report: dict[str, Any], roles: dict[tuple, str]) -> list[str]:
    """Three to five short follow-up requests the user can copy to their agent. No identifiers in share mode."""
    scope = report["scope"]
    share = bool(scope.get("share"))
    if scope.get("session_id"):
        prompts = ["Show this month's usage across all my agents",
                   "Compare this session with my average session this month"]
        if any(role == "subagent" for role in roles.values()):
            prompts.append("Which subagent in this session cost the most, and why?")
        prompts.append("What fills this session's context, and how can I shrink it?")
    else:
        prompts = ["Show the same report for one agent only" if report.get("comparison") else "Compare with the previous month"]
        costs: dict[str, float] = defaultdict(float)
        for row in report["sessions"]:
            costs[str(row.get("agent"))] += row.get("cost_lower_usd") or 0
        if len(costs) > 1:
            top_agent = max(costs, key=costs.get)
            prompts.append(f"Only {AGENT_NAMES.get(top_agent, top_agent)} sessions")
        # Rank by the same tree totals the Overview shows: a subagent's cost belongs to the session that started it.
        parents = {(row.get("agent"), row.get("session_id")): row.get("parent_session_id")
                   for row in report["sessions"] if row.get("role") == "subagent" and row.get("parent_session_id")}
        tree_cost: dict[tuple, float] = defaultdict(float)
        for row in report["sessions"]:
            owner, seen = (row.get("agent"), row.get("session_id")), set()
            while owner in parents and owner not in seen:
                seen.add(owner)
                owner = (owner[0], parents[owner])
            tree_cost[owner] += row.get("cost_lower_usd") or 0
        if tree_cost:
            (top_agent, top_sid), _ = max(tree_cost.items(), key=lambda item: item[1])
            sid = str(top_sid or "")
            prompts.append("Analyze the most expensive session in detail" +
                           ("" if share else f" ({top_agent}:{sid[:8] if len(sid) > 12 else sid})"))
        prompts.append("Which tools and skills add the most to my context?")
    if not share:
        prompts.append("Make a share version of this report for a course")
    return prompts[:5]


def plural(n: int | float, singular: str, many: str | None = None) -> str:
    """A count with its noun: '1 call', '2 calls'."""
    return f"{n:,} {singular if n == 1 else many or singular + 's'}"


# Built-in subagent types stay readable in share mode; custom agent names are pseudonymized like tool names.
PUBLIC_AGENT_TYPES = {"Explore", "Plan", "general-purpose", "statusline-setup", "output-style-setup", "claude-code-guide",
                      "explorer", "worker", "default", "review", "compact"}


def pseudonymize(report: dict[str, Any]) -> dict[str, Any]:
    report = deepcopy(report)
    sensitive = {"id", "source_id", "session_id", "parent_session_id", "ancestor_session_id", "account", "device", "name",
                 "bucket", "task", "provider"}
    names: dict[str, str] = {}
    salt = secrets.token_hex(24)
    public_categories = {"instructions", "skill_catalog", "loaded_skills", "tool_schemas", "user_messages",
                         "assistant_messages", "tool_results", "tool_arguments", "environment",
                         "compaction_summary", "plugin_instructions", "system_prompt",
                         "harness_reminders", "subagent_reports", "reasoning", "mcp_instructions",
                         "deferred_tool_list"}
    def visit(value, parent=""):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "name" and parent == "categories" and item in public_categories:
                    continue
                if key in ("title", "session_title", "ancestor_title") or (key == "description" and parent == "sessions"):
                    # Titles and subagent descriptions are free text that can name clients; the pseudonymized ID is shown instead.
                    value[key] = None
                elif key == "agent_type" and parent == "sessions" and isinstance(item, str) and item not in PUBLIC_AGENT_TYPES:
                    value[key] = names.setdefault(item, "item-" + digest(salt, item)[:10])
                elif key == "source_roots":
                    value[key] = None
                elif key == "name" and parent == "categories" and isinstance(item, str) and item.startswith("mcp_tools:"):
                    value[key] = "mcp_tools:" + names.setdefault(item, "item-" + digest(salt, item)[:10])
                elif key in sensitive and isinstance(item, str):
                    value[key] = names.setdefault(item, "item-" + digest(salt, item)[:10])
                elif key == "label" and parent == "sessions" and isinstance(item, str) and ":" in item:
                    # "agent:session" keeps its agent and reuses the session's pseudonym, as Current context shows it.
                    agent, _, sid = item.partition(":")
                    value[key] = agent + ":" + names.setdefault(sid, "item-" + digest(salt, sid)[:10])
                elif key == "label" and parent == "tasks" and item == "unclassified":
                    # A fixed word, not a name: the dashboard hides the task table when nothing was classified.
                    continue
                elif key == "label" and parent in ("sessions", "tasks", "attribution") and isinstance(item, str):
                    value[key] = names.setdefault(item, "item-" + digest(salt, item)[:10])
                else:
                    visit(item, key)
        elif isinstance(value, list):
            for item in value:
                visit(item, parent)
    visit(report)
    # Free-form insight strings are generated from identifiers; remove them for share exports.
    report["insights"] = [{"title": "Share mode", "evidence": "Identifiers were pseudonymized.",
                           "action": "Inspect the local report for named recommendations."}]
    return report
