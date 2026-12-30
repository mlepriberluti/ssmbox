"""Local multi-account / multi-region EC2 instance cache with TTL and partial-failure preservation."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn

from ssmbox import paths
from ssmbox.aws import (
    collect_instances,
    create_session,
    get_az_id_map,
    get_profiles,
    get_ssm_info,
    is_auth_error,
    make_client,
    try_sso_login,
)
from ssmbox.config import resolve_default_region, write_json_atomic
from ssmbox.constants import console
from ssmbox.helpers import instance_matches, normalize_platform

# Fields describing live state that must not be persisted in the cache.
_TRANSIENT_FIELDS = ("profile", "region", "ssm_ping")

# Memoize parsed cache keyed on (path, mtime_ns, size) to avoid re-reading MBs of JSON
# on every interactive menu redraw while staying safe when paths change in tests.
_memo: dict[str, Any] = {"key": None, "data": None}


def reset_cache_memo() -> None:
    """Clear the in-memory cache memo (useful after external writes or in tests)."""
    _memo.update(key=None, data=None)


def _file_key() -> tuple[str, int, int] | None:
    target = paths.cache_file()
    try:
        st = os.stat(target)
    except OSError:
        return None
    return (str(target), st.st_mtime_ns, st.st_size)


def load_cache() -> dict[str, Any] | None:
    key = _file_key()
    if key is None:
        reset_cache_memo()
        return None
    if _memo["key"] == key:
        return _memo["data"]
    try:
        with open(paths.cache_file(), encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return None
    _memo.update(key=key, data=data)
    return data


def write_cache(cache_data: dict[str, Any]) -> None:
    """Atomically write the cache file with ``0600`` permissions and update the memo."""
    write_json_atomic(paths.cache_file(), cache_data, indent=None, mode=0o600)
    _memo.update(key=_file_key(), data=cache_data)


def clear_cache() -> bool:
    """Delete the local instance cache file if present. Returns True if removed."""
    target = paths.cache_file()
    reset_cache_memo()
    if target.exists():
        target.unlink()
        return True
    return False


def is_cache_valid(config: dict[str, Any]) -> bool:
    cache = load_cache()
    if cache is None:
        return False
    last_updated = cache.get("last_updated")
    if not last_updated:
        return False
    try:
        updated_dt = datetime.fromisoformat(last_updated)
        if updated_dt.tzinfo is None:
            updated_dt = updated_dt.replace(tzinfo=timezone.utc)
        age_days = (datetime.now(timezone.utc) - updated_dt).days
        return age_days < int(config.get("cache_expiry_days", 14))
    except Exception:
        return False


def get_cache_age_string() -> str:
    """Human-readable age of the last *full* cache build."""
    cache = load_cache()
    if not cache:
        return "no cache"
    last_updated = cache.get("last_updated")
    if not last_updated:
        return "never fully built"
    try:
        updated_dt = datetime.fromisoformat(last_updated)
        if updated_dt.tzinfo is None:
            updated_dt = updated_dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - updated_dt
        total_seconds = int(delta.total_seconds())
        if total_seconds < 60:
            return "just now"
        if total_seconds < 3600:
            return f"{total_seconds // 60}m ago"
        if total_seconds < 86400:
            return f"{total_seconds // 3600}h ago"
        return f"{delta.days}d ago"
    except Exception:
        return "unknown age"


def count_cached_instances(cache: dict[str, Any] | None) -> int:
    if not cache or "instances" not in cache:
        return 0
    return sum(
        len(insts)
        for regions in cache["instances"].values()
        for insts in regions.values()
    )


def build_cache(
    config: dict[str, Any],
    session_factory: Any = None,
    show_progress: bool = True,
) -> dict[str, Any] | None:
    """Rebuild the multi-account / multi-region EC2 instance cache in parallel.

    Falls back to discovered ``~/.aws`` profiles when ``config['profiles']`` is empty.
    Preserves previous entries for targets that fail (e.g. expired SSO or throttling)
    and does not mark the cache fresh if every target failed.
    """
    profiles = list(config.get("profiles") or []) or list(get_profiles())
    regions = list(config.get("regions") or []) or [resolve_default_region(config)]
    if not profiles:
        console.print(
            "[yellow]⚠ No AWS profiles configured in config.yaml or found in ~/.aws. "
            "Run `ssmbox init` to configure profiles.[/]"
        )
        return None

    previous_cache = load_cache() or {}
    previous_instances = previous_cache.get("instances") or {}
    all_instances: dict[str, dict[str, list[dict[str, Any]]]] = {
        p: {r: [] for r in regions} for p in profiles
    }
    targets = [(p, r) for p in profiles for r in regions]
    total_tasks = len(targets)
    failed: list[str] = []
    succeeded = 0
    make_sess = session_factory or create_session

    def _fetch_target(profile: str, region: str) -> tuple[str, str, list[dict[str, Any]] | None, str]:
        try:
            session = make_sess(profile_name=profile, region_name=region)
            make_client(session, "sts", region_name=region).get_caller_identity()
        except Exception as exc:
            if session_factory is None and is_auth_error(exc) and try_sso_login(profile):
                try:
                    session = make_sess(profile_name=profile, region_name=region)
                except Exception as retry_exc:
                    return profile, region, None, str(retry_exc)
            else:
                return profile, region, None, str(exc)

        try:
            az_map = get_az_id_map(session, region)
            insts = collect_instances(session, region, az_map)
            ids = [i["id"] for i in insts]
            if ids:
                ssm_info = get_ssm_info(session, region, ids)
                for inst in insts:
                    info = ssm_info.get(inst["id"], {})
                    plat = normalize_platform(info.get("platform", ""))
                    if plat:
                        inst["platform"] = plat
                    if info.get("agent_version"):
                        inst["agent_version"] = info["agent_version"]
            return profile, region, insts, ""
        except Exception as exc:
            return profile, region, None, str(exc)

    def _run_pool(on_target_done: Any = None) -> None:
        nonlocal succeeded
        with ThreadPoolExecutor(max_workers=min(16, max(1, total_tasks))) as executor:
            futures = {executor.submit(_fetch_target, p, r): (p, r) for p, r in targets}
            for fut in as_completed(futures):
                p, r = futures[fut]
                try:
                    _, _, insts, err = fut.result()
                except Exception as exc:
                    insts, err = None, str(exc)
                if insts is None:
                    label = f"{p}/{r}" + (f" ({err})" if err else "")
                    failed.append(label)
                    prev = (previous_instances.get(p) or {}).get(r, [])
                    all_instances[p][r] = list(prev)
                else:
                    succeeded += 1
                    all_instances[p][r] = insts
                if on_target_done is not None:
                    on_target_done(p, r)

    if show_progress:
        console.print()
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("Building instance cache…", total=total_tasks)

            def _advance(p: str, r: str) -> None:
                progress.update(task, description=f"Indexed [cyan]{p}[/] / [cyan]{r}[/]")
                progress.advance(task)

            _run_pool(on_target_done=_advance)
    else:
        _run_pool()

    # Only mark the cache fresh if at least one target succeeded.
    last_updated = (
        datetime.now(timezone.utc).isoformat()
        if succeeded > 0
        else previous_cache.get("last_updated")
    )
    cache_data: dict[str, Any] = {
        "last_updated": last_updated,
        "instances": all_instances,
    }
    try:
        write_cache(cache_data)
        total = count_cached_instances(cache_data)
        if succeeded > 0:
            console.print(
                f"[green]✓ Cache built — {total} instances across "
                f"{len(profiles)} profile(s) × {len(regions)} region(s).[/]"
            )
        if failed:
            console.print(
                f"[yellow]⚠ Could not refresh {len(failed)} target(s): "
                f"{', '.join(sorted(failed)[:5])}"
                f"{'…' if len(failed) > 5 else ''} — kept previous entries for those.[/]"
            )
    except Exception as exc:
        console.print(f"[red]✗ Failed to write cache: {exc}[/]")
    return cache_data


def add_instances_to_cache(
    instances: list[dict[str, Any]],
    profile: str | None = None,
    region: str | None = None,
) -> None:
    """Merge instances found by a live search into the cache without bumping ``last_updated``."""
    if not instances:
        return
    cache = load_cache() or {"last_updated": None, "instances": {}}
    all_instances = cache.setdefault("instances", {})

    for inst in instances:
        p = inst.get("profile", profile)
        r = inst.get("region", region)
        if not p or not r:
            continue
        bucket = all_instances.setdefault(p, {}).setdefault(r, [])
        clean = {k: v for k, v in inst.items() if k not in _TRANSIENT_FIELDS}
        for existing in bucket:
            if existing.get("id") == inst["id"]:
                existing.update(clean)
                break
        else:
            bucket.append(clean)

    try:
        write_cache(cache)
    except Exception:
        pass


def search_cache(
    cache: dict[str, Any] | None,
    search_string: str | None,
    profile_filter: str | None = None,
    region_filter: str | None = None,
    tag_filters: Any = None,
    platform_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Return matching instances from cache as a flat list with profile/region metadata."""
    results: list[dict[str, Any]] = []
    if not cache or "instances" not in cache:
        return results
    for profile, regions in cache["instances"].items():
        if profile_filter and profile_filter != "__ALL__" and profile != profile_filter:
            continue
        for region, instances in regions.items():
            if region_filter and region != region_filter:
                continue
            for inst in instances:
                if not instance_matches(
                    inst,
                    search_string,
                    tag_filters=tag_filters,
                    platform_filter=platform_filter,
                ):
                    continue
                results.append({**inst, "profile": profile, "region": region})
    return results


def cache_needs_platform_upgrade(cache: dict[str, Any] | None) -> bool:
    """True when cached entries lack the ``platform`` field or are mostly empty."""
    if not cache:
        return False
    total = 0
    empty = 0
    for profile_data in cache.get("instances", {}).values():
        for region_instances in profile_data.values():
            for inst in region_instances:
                total += 1
                if "platform" not in inst:
                    return True
                if not inst.get("platform"):
                    empty += 1
    return total > 0 and (empty / total) > 0.5
