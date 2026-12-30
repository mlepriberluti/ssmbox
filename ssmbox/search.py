"""Search prompt and multi-term resolution shared by every flow.

A search is one or more comma-separated terms (e.g. ``web-01, api-01, db-01``).
Each term matches Name tag / Instance ID / Private IP / tag values as a
case-insensitive substring.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import questionary
from prompt_toolkit.completion import Completer, Completion
from rich.markup import escape

from ssmbox.cache import load_cache, search_cache
from ssmbox.config import load_history, load_search_history, save_search_term
from ssmbox.constants import console
from ssmbox.helpers import (
    extract_inline_filters,
    instance_matches,
    parse_platform_filter,
    parse_tag_filters,
    parse_terms,
    sort_instances,
)

SEARCH_INSTRUCTION = "(comma-separate · tag:K=V · os:linux|windows · Tab/↓ · empty = all)"
MAX_SUGGESTIONS = 40


class TermCompleter(Completer):
    """Completes the term under the cursor (text after the last comma).

    Empty term -> recent searches. Otherwise recent searches and cached server
    names that contain what was typed. Terms already entered are not offered.
    """

    def __init__(
        self,
        history: list[str] | None,
        names: list[tuple[str, str]] | None,
        recent: list[tuple[str, str]] | None = None,
    ):
        self.history = list(history or [])
        self.names = list(names or [])  # [(name, meta)]
        self.recent = list(recent or [])  # [(name_or_id, meta)]

    def get_completions(self, document: Any, _complete_event: Any) -> Iterable[Completion]:
        before = document.text_before_cursor
        head, _, token_raw = before.rpartition(",")
        token = token_raw.lstrip()
        q = token.strip().lower()
        start = -len(token)
        already = {t.lower() for t in parse_terms(head)}

        shown: set[str] = set()
        count = 0

        def _offer(text: str, meta: str) -> Completion | None:
            nonlocal count
            key = text.lower()
            if key in shown or key in already or key == q:
                return None
            shown.add(key)
            count += 1
            return Completion(text, start_position=start, display_meta=meta)

        for target, meta in self.recent:
            if count >= MAX_SUGGESTIONS:
                return
            if not q or q in target.lower():
                comp = _offer(target, meta)
                if comp:
                    yield comp
        for hist in self.history:
            if count >= MAX_SUGGESTIONS:
                return
            if not q or q in hist.lower():
                comp = _offer(hist, "recent search")
                if comp:
                    yield comp
        if not q:
            return
        for name, meta in self.names:
            if count >= MAX_SUGGESTIONS:
                return
            if q in name.lower():
                comp = _offer(name, meta)
                if comp:
                    yield comp


def recent_connection_suggestions() -> list[tuple[str, str]]:
    """Recent connected server names (from shared ``last_session.json``) for search completion."""
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in load_history():
        inst = item.get("instance") or {}
        name = str(inst.get("name") or "").strip()
        iid = str(inst.get("id") or "").strip()
        label = name if (name and name != "N/A") else iid
        if not label or label.lower() in seen:
            continue
        seen.add(label.lower())
        profile = item.get("profile") or ""
        region = item.get("region") or ""
        loc = f"{profile}/{region}" if profile and region else (profile or region)
        meta = f"recent connection · {loc}" if loc else "recent connection"
        entries.append((label, meta))
    return entries


def cached_names(cache: dict[str, Any] | None) -> list[tuple[str, str]]:
    """Server names from the cache with a ``profile/region`` (and count if duplicated) hint."""
    grouped: dict[str, list[str]] = {}
    for profile, regions in ((cache or {}).get("instances") or {}).items():
        for region, insts in regions.items():
            loc = f"{profile}/{region}"
            for inst in insts:
                name = inst.get("name")
                if name and name != "N/A":
                    grouped.setdefault(str(name), []).append(loc)

    entries: list[tuple[str, str]] = []
    for name, locs in grouped.items():
        if len(locs) == 1:
            meta = locs[0]
        else:
            unique_locs = sorted(set(locs))
            meta = f"{unique_locs[0]} (×{len(locs)})" if len(unique_locs) == 1 else f"{len(locs)} hosts across {len(unique_locs)} targets"
        entries.append((name, meta))
    return sorted(entries, key=lambda kv: kv[0].lower())


def prompt_search(message: str = "Search servers:", default: str = "") -> str | None:
    """Prompt for a search with Tab completion. Returns normalised string or ``None``."""
    history = load_search_history()
    recent = recent_connection_suggestions()
    question = questionary.text(
        message,
        default=default,
        instruction=SEARCH_INSTRUCTION,
        completer=TermCompleter(history, cached_names(load_cache()), recent=recent),
        complete_while_typing=True,
    )
    if (history or recent) and not default:
        app = question.application
        app.pre_run_callables.append(lambda: app.current_buffer.start_completion(select_first=False))
    answer = question.ask()
    if answer is None:
        return None
    normalised = ", ".join(parse_terms(answer))
    save_search_term(normalised)
    return normalised


@dataclass
class Resolution:
    terms: list[str]
    by_term: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    instances: list[dict[str, Any]] = field(default_factory=list)
    live_terms: list[str] = field(default_factory=list)

    @property
    def missing(self) -> list[str]:
        return [t for t in self.terms if not self.by_term.get(t)]

    @property
    def unambiguous(self) -> bool:
        """Every term matched exactly one server."""
        return bool(self.terms) and all(len(self.by_term.get(t, [])) == 1 for t in self.terms)


def _should_go_live(live_fallback: Any, missing: list[str]) -> bool:
    if callable(live_fallback):
        return bool(live_fallback(missing))
    return bool(live_fallback)


def _dedupe(instances: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for inst in instances:
        iid = inst["id"]
        if iid in seen:
            continue
        seen.add(iid)
        out.append(inst)
    return out


def resolve_terms(
    config: dict[str, Any],
    search: str | list[str] | None,
    profile_filter: str | None = None,
    region_filter: str | None = None,
    live_fallback: Any = True,
    tag_filters: Any = None,
    platform_filter: str | None = None,
) -> Resolution:
    """Resolve a search term-by-term: cache first, then one parallel live AWS search
    for only the terms the cache could not match.
    """
    from ssmbox.aws import targeted_live_search

    if isinstance(search, str):
        terms, inline_tags, inline_platform = extract_inline_filters(search)
    else:
        terms, inline_tags, inline_platform = list(search or []), [], None

    merged_tags = parse_tag_filters(list(tag_filters or []) + inline_tags)
    merged_platform = parse_platform_filter(platform_filter) or inline_platform
    filter_kwargs: dict[str, Any] = {}
    if merged_tags:
        filter_kwargs["tag_filters"] = merged_tags
    if merged_platform:
        filter_kwargs["platform_filter"] = merged_platform

    res = Resolution(terms=terms)
    cache = load_cache()

    def _call_live(query_str: str) -> list[dict[str, Any]]:
        try:
            raw = targeted_live_search(
                config,
                query_str,
                profile_filter=profile_filter,
                region_filter=region_filter,
                **filter_kwargs,
            )
        except TypeError:
            raw = targeted_live_search(
                config,
                query_str,
                profile_filter=profile_filter,
                region_filter=region_filter,
            )
        return [
            i
            for i in raw
            if instance_matches(
                i,
                query_str,
                tag_filters=merged_tags,
                platform_filter=merged_platform,
            )
        ]

    if not terms:
        found = (
            search_cache(
                cache,
                "",
                profile_filter,
                region_filter,
                tag_filters=merged_tags,
                platform_filter=merged_platform,
            )
            if cache
            else []
        )
        if not found and _should_go_live(live_fallback, []):
            found = _call_live("")
        res.instances = sort_instances(_dedupe(found))
        return res

    for term in terms:
        res.by_term[term] = (
            search_cache(
                cache,
                term,
                profile_filter,
                region_filter,
                tag_filters=merged_tags,
                platform_filter=merged_platform,
            )
            if cache
            else []
        )

    missing = res.missing
    if missing and _should_go_live(live_fallback, missing):
        res.live_terms = missing
        live = _call_live(",".join(missing))
        for term in missing:
            res.by_term[term] = [
                i
                for i in live
                if instance_matches(
                    i,
                    term,
                    tag_filters=merged_tags,
                    platform_filter=merged_platform,
                )
            ]

    union = [inst for term in terms for inst in res.by_term[term]]
    res.instances = sort_instances(_dedupe(union))
    return res


def print_term_summary(res: Resolution) -> None:
    """Print ``web-01 → 1 · api-01 → 1 · foo → not found`` when 2+ terms or a miss."""
    if len(res.terms) < 2 and not res.missing:
        return
    parts = []
    for term in res.terms:
        count = len(res.by_term.get(term, []))
        safe_term = escape(term)
        if count == 0:
            parts.append(f"[red]{safe_term} → not found[/]")
        elif count == 1:
            parts.append(f"[green]{safe_term} → 1[/]")
        else:
            parts.append(f"[yellow]{safe_term} → {count}[/]")
    console.print("[dim]Matches:[/] " + " [dim]·[/] ".join(parts))
