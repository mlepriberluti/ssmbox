"""Interactive questionary/Rich workflows for ssmbox."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

import questionary

from ssmbox import paths
from ssmbox.aws import (
    check_instance_alive,
    fetch_live_tags,
    get_profiles,
    get_security_group_details,
    targeted_live_search,
    validate_credentials,
)
from ssmbox.cache import build_cache, get_cache_age_string, search_cache
from ssmbox.config import (
    add_favorite,
    is_favorite,
    load_favorites,
    load_grid_config,
    load_history,
    load_port_presets,
    load_shell_config,
    remove_favorite,
    resolve_default_region,
    save_config,
    save_port_presets,
)
from ssmbox.connection import batch_remote_command, dispatch_connection
from ssmbox.constants import (
    AWS_REGIONS,
    CACHE_EXPIRY_OPTIONS,
    DEFAULT_SSM_PLUGIN_URL,
    GO_BACK,
    GRID_TERMINALS,
    MAX_TABLE_PREVIEW_ROWS,
    PROD_ENVIRONMENTS,
    console,
)
from ssmbox.grid import flow_grid, refresh_from_cache
from ssmbox.helpers import (
    copy_to_clipboard,
    default_download_dir,
    detect_platform,
    display_instance_card,
    display_instance_tags,
    display_security_groups,
    export_instances_csv,
    get_env_tag,
    instance_label,
    instance_table,
    prompt_go_back,
    sort_instances,
)
from ssmbox.search import print_term_summary, prompt_search, resolve_terms
from ssmbox.transfer_ui import pick_s3_bucket

# ── Shared server menu ────────────────────────────────────────────────────────


def connection_mode_choices(instance: dict[str, Any] | None) -> list[Any]:
    modes = [
        questionary.Choice("Shell session", value="shell"),
        questionary.Choice("🖥️  Grid (add more servers, or several terminals to this one)", value="grid"),
        questionary.Choice("Port forwarding", value="port_forward"),
        questionary.Choice("🌐 Remote host forwarding (e.g., RDS)", value="remote_host_forward"),
        questionary.Choice("Run remote command", value="remote_cmd"),
        questionary.Choice("📁 File transfer (In-band SSM / S3 / SSH)", value="file_transfer"),
    ]
    plat = detect_platform(instance or {})
    if plat == "Windows":
        modes.append(questionary.Choice("🖥  Quick RDP", value="quick_rdp"))
    if plat == "Linux":
        modes.append(questionary.Choice("⚡ Quick file transfer (via SSM SSH)", value="ssh_file_transfer"))
        modes.append(questionary.Choice("🐧 Quick SFTP", value="quick_sftp"))
    return modes


def utility_choices() -> list[Any]:
    return [
        questionary.Choice("📋 Copy SSM command to clipboard", value="copy_cmd"),
        questionary.Choice("📋 Copy IP to clipboard", value="copy_ip"),
        questionary.Choice("📋 Copy Instance ID to clipboard", value="copy_id"),
        questionary.Choice("🛡️  Get security group details", value="sg_details"),
    ]


def select_connection_mode(instance: dict[str, Any] | None = None) -> Any:
    """Prompt user for connection mode, including Quick RDP/SFTP by platform."""
    return prompt_go_back(connection_mode_choices(instance), "Connection mode:")


def post_connection_menu() -> Any:
    return questionary.select(
        "What next?",
        choices=[
            questionary.Choice("↻ Reconnect to same server", value="reconnect"),
            questionary.Choice("↩ Start over", value="start_over"),
            questionary.Choice("✕ Exit", value="exit"),
        ],
    ).ask()


def _copy(text: str, what: str) -> None:
    if text and text != "N/A" and copy_to_clipboard(text):
        console.print(f"[green]✓ {what} copied to clipboard.[/]")
    else:
        console.print(f"[yellow]⚠ Clipboard unavailable or nothing to copy. {what}: {text}[/]")


def run_utility_action(action: str, profile: str, region: str, instance: dict[str, Any]) -> bool:
    """Handle copy/info utility actions. Returns True if ``action`` was handled."""
    if action == "copy_cmd":
        _copy(
            f"aws ssm start-session --target {instance['id']} --region {region} --profile {profile}",
            "SSM command",
        )
    elif action == "copy_ip":
        _copy(str(instance.get("ip", "")), "IP")
    elif action == "copy_id":
        _copy(str(instance["id"]), "Instance ID")
    elif action == "sg_details":
        session = validate_credentials(profile, region)
        if session:
            with console.status("[cyan]Retrieving and resolving security groups…[/]"):
                sg_details = get_security_group_details(session, region, instance["id"])
            display_security_groups(sg_details)
    else:
        return False
    return True


def run_connection(
    config: dict[str, Any],
    mode: str,
    profile: str,
    region: str,
    instance: dict[str, Any],
) -> str:
    """Run a connection mode, then offer to reconnect. Returns ``'menu'`` or ``'exit'``."""
    if mode == "grid":
        return flow_grid(config, seed=[{**instance, "profile": profile, "region": region}])

    while True:
        dispatch_connection(mode, profile, region, instance, config=config)
        action = post_connection_menu()
        if action == "reconnect":
            continue
        if action == "start_over":
            return "menu"
        return "exit"


def server_menu(
    config: dict[str, Any],
    profile: str,
    region: str,
    instance: dict[str, Any],
    favorites_mode: str = "toggle",
) -> str:
    """Detail card + action menu for one server."""
    instance = {**instance, "profile": profile, "region": region}
    display_instance_card(instance)

    fav = is_favorite(instance["id"])
    choices = connection_mode_choices(instance) + utility_choices()
    if favorites_mode == "remove":
        choices.append(questionary.Choice("🗑  Remove from favorites", value="remove_fav"))
    else:
        choices.append(
            questionary.Choice(
                "★ Remove from favorites" if fav else "☆ Add to favorites",
                value="toggle_fav",
            )
        )

    action = prompt_go_back(choices, "Action:")
    if action is None or action == GO_BACK:
        return "menu"
    if action == "remove_fav" or (action == "toggle_fav" and fav):
        remove_favorite(instance["id"])
        return "menu"
    if action == "toggle_fav":
        add_favorite(profile, region, instance)
        return "menu"
    if run_utility_action(action, profile, region, instance):
        return "menu"
    if action == "grid":
        return run_connection(config, action, profile, region, instance)

    if validate_credentials(profile, region) is None:
        return "menu"
    with console.status("[cyan]Checking instance status…[/]"):
        state = check_instance_alive(profile, region, instance["id"])
    if state and state != "running":
        console.print(
            f"[red]⚠ Instance {instance.get('name', instance['id'])} is '{state}', not 'running'.[/]"
        )
        if not questionary.confirm("Try to connect anyway?", default=False).ask():
            return "menu"

    return run_connection(config, action, profile, region, instance)


# ── Connect (single server) ───────────────────────────────────────────────────


def _no_results_menu(
    config: dict[str, Any],
    query: str,
    profile: str | None,
    region: str | None,
) -> list[dict[str, Any]] | str:
    action = questionary.select(
        "What would you like to do?",
        choices=[
            questionary.Choice("🔍  Search with a different query", value="retry"),
            questionary.Choice("🔄  Rebuild entire cache (all servers)", value="rebuild"),
            questionary.Choice("← Back to main menu", value="menu"),
        ],
    ).ask()
    if action == "retry":
        return flow_connect(config)
    if action == "rebuild":
        cache = build_cache(config)
        found = search_cache(cache, query, profile, region) if cache else []
        if found:
            return found
        console.print("[yellow]⚠ Still no results after cache rebuild.[/]")
    return "menu"


def _pick_server(
    config: dict[str, Any],
    query: str,
    instances: list[dict[str, Any]],
    profile: str | None,
    region: str | None,
) -> dict[str, Any] | str | None:
    """Server picker with preview cap for large fleets (100-500+ instances)."""
    while True:
        console.print()
        console.print(f"[dim]Cache updated: {get_cache_age_string()}[/]")
        if len(instances) > MAX_TABLE_PREVIEW_ROWS:
            console.print(
                instance_table(instances, show_account=True, max_rows=MAX_TABLE_PREVIEW_ROWS)
            )
            console.print(
                f"[dim]Showing first {MAX_TABLE_PREVIEW_ROWS} of {len(instances)} matches — "
                "type in the picker below to filter interactively.[/]"
            )
        else:
            console.print(instance_table(instances, show_account=True))
        console.print()

        choices = [questionary.Choice(instance_label(i), value=i) for i in sort_instances(instances)]
        if len(instances) > 1:
            choices.append(
                questionary.Choice("🖥️  Grid: connect to several of these (all pre-ticked)", value="__GRID__")
            )
            choices.append(
                questionary.Choice("⚡ Run a command on all listed servers", value="__BATCH__")
            )
        choices.append(questionary.Choice("🔍 Server not listed? Live search on AWS (fast)", value="__LIVE__"))
        choices.append(questionary.Choice("🔄 Server not listed? Rebuild entire cache", value="__REFRESH__"))

        picked = prompt_go_back(choices, "Select a server:", use_search_filter=True)
        if picked is None or picked == GO_BACK:
            return None
        if picked == "__GRID__":
            return flow_grid(config, candidates=instances)
        if picked == "__BATCH__":
            return flow_batch_command(config, instances)
        if picked == "__LIVE__":
            q = prompt_search("Live search on AWS (name, IP, ID, tag):", default=query)
            if q is None:
                continue
            live = targeted_live_search(config, q, profile_filter=profile, region_filter=region)
            if not live:
                console.print(f"[yellow]⚠ No live instances matching '{q}'.[/]")
                continue
            console.print(f"[dim]Found {len(live)} live result(s) and updated cache.[/]")
            query, instances = q, list({i["id"]: i for i in live}.values())
            continue
        if picked == "__REFRESH__":
            cache = build_cache(config)
            refreshed = search_cache(cache, query, profile, region) if cache else []
            if not refreshed:
                console.print("[yellow]⚠ Still no results after cache refresh.[/]")
                continue
            instances = refreshed
            continue
        return picked


def flow_connect(config: dict[str, Any], cli_args: Any = None) -> str:
    """Search (cache -> live fallback per term) and connect to one server."""
    profile = getattr(cli_args, "profile", None)
    region = getattr(cli_args, "region", None)
    cli_search = getattr(cli_args, "search", None)
    tag_filters = getattr(cli_args, "tag", None)
    platform_filter = getattr(cli_args, "platform", None)

    if cli_search is not None:
        query = cli_search
    else:
        query = prompt_search("Search servers:")
        if query is None:
            return "menu"

    res = resolve_terms(
        config,
        query,
        profile_filter=profile,
        region_filter=region,
        tag_filters=tag_filters,
        platform_filter=platform_filter,
    )
    print_term_summary(res)
    instances = res.instances
    if res.live_terms and instances:
        console.print(f"[dim]Searched AWS live for: {', '.join(res.live_terms)} (cache updated).[/]")

    if not instances:
        console.print(f"[yellow]⚠ No instances found matching '{query}'.[/]")
        outcome = _no_results_menu(config, query, profile, region)
        if isinstance(outcome, str):
            return outcome
        instances = outcome

    if cli_search and len(instances) == 1:
        selected: dict[str, Any] | str | None = instances[0]
    else:
        selected = _pick_server(config, query, instances, profile, region)
    if selected is None:
        return "menu"
    if isinstance(selected, str):
        return selected
    return server_menu(config, selected["profile"], selected["region"], selected)


def flow_batch_command(config: dict[str, Any], instances: list[dict[str, Any]]) -> str:
    """Run one command on every listed server after explicit confirmation."""
    command = questionary.text(f"Command to run on all {len(instances)} listed server(s):").ask()
    if not command:
        return "menu"
    prod = sum(1 for i in instances if get_env_tag(i).lower() in PROD_ENVIRONMENTS)
    console.print(
        instance_table(instances, show_account=True, max_rows=MAX_TABLE_PREVIEW_ROWS)
    )
    if len(instances) > MAX_TABLE_PREVIEW_ROWS:
        console.print(f"[dim]… and {len(instances) - MAX_TABLE_PREVIEW_ROWS} more server(s).[/]")
    prod_note = f" — {prod} of them PRODUCTION" if prod else ""
    if not questionary.confirm(
        f"Run `{command}` on these {len(instances)} server(s){prod_note}?",
        default=False,
    ).ask():
        console.print("[dim]Cancelled.[/]")
        return "menu"
    batch_remote_command(config, instances, command)
    return "menu"


# ── Recent / Favorites ────────────────────────────────────────────────────────


def _saved_entry_choices(
    entries: list[dict[str, Any]],
    prefix: str = "",
    with_time: bool = False,
) -> list[Any]:
    current = refresh_from_cache([
        {**e.get("instance", {}), "profile": e.get("profile"), "region": e.get("region")}
        for e in entries
    ])
    choices = []
    for entry, inst in zip(entries, current, strict=True):
        when = f"  [{entry.get('timestamp', '')[:10]}]" if with_time else ""
        label = (
            f"{prefix}{instance_label(inst, show_profile=False)} — "
            f"{entry.get('profile', '?')}/{entry.get('region', '?')}{when}"
        )
        choices.append(questionary.Choice(label, value=inst))
    return choices


def flow_recent(config: dict[str, Any]) -> str:
    recent = load_history()
    if not recent:
        console.print("[yellow]⚠ No recent connections.[/]")
        return "menu"
    selected = prompt_go_back(
        _saved_entry_choices(recent, with_time=True),
        "Recent connections:",
        use_search_filter=True,
    )
    if selected is None or selected == GO_BACK:
        return "menu"
    return server_menu(config, selected["profile"], selected["region"], selected)


def flow_favorites(config: dict[str, Any]) -> str:
    favs = load_favorites()
    if not favs:
        console.print("[yellow]⚠ No favorites yet. Add servers from the Connect flow.[/]")
        return "menu"
    selected = prompt_go_back(
        _saved_entry_choices(favs, prefix="⭐ "),
        "Favorites:",
        use_search_filter=True,
    )
    if selected is None or selected == GO_BACK:
        return "menu"
    return server_menu(config, selected["profile"], selected["region"], selected, favorites_mode="remove")


# ── Quick lookup ──────────────────────────────────────────────────────────────


def _ask_live(missing: list[str]) -> bool:
    question = (
        f"No cached match for {', '.join(missing)}. Search AWS live?"
        if missing
        else "Cache is empty. Search AWS live?"
    )
    return bool(questionary.confirm(question, default=True).ask())


def flow_quick_lookup(config: dict[str, Any]) -> str:
    query = prompt_search("Look up servers (name, ID, IP, tag):")
    if query is None:
        return "menu"

    res = resolve_terms(config, query, live_fallback=_ask_live)
    print_term_summary(res)
    results = res.instances
    if not results:
        console.print("[yellow]⚠ No instances found matching criteria.[/]")
        return "menu"

    console.print()
    console.print(instance_table(results, show_account=True))
    console.print(f"\n[dim]{len(results)} result(s) found.[/]")

    action = questionary.select(
        "Action:",
        choices=[
            questionary.Choice("← Back", value=GO_BACK),
            questionary.Choice("🏷  View tags (live from AWS)", value="tags"),
            questionary.Choice("📋 Copy an IP to clipboard", value="copy_ip"),
            questionary.Choice("💾 Export to CSV file", value="csv_file"),
            questionary.Choice("📄 Copy table as CSV to clipboard", value="csv_clip"),
        ],
    ).ask()

    if action == "tags":
        if len(results) == 1:
            targets = results
        else:
            tag_choices = [questionary.Choice("All listed instances", value="__ALL__")]
            tag_choices += [questionary.Choice(f"{r['name']} ({r['id']})", value=r) for r in results]
            picked = prompt_go_back(tag_choices, "Fetch tags for:", use_search_filter=True)
            if picked is None or picked == GO_BACK:
                return "menu"
            targets = results if picked == "__ALL__" else [picked]

        with console.status("[cyan]Fetching live tags from AWS…[/]"):
            tag_map = fetch_live_tags(targets)

        if not tag_map:
            console.print("[yellow]⚠ No tags retrieved.[/]")
        else:
            console.print()
            for inst in targets:
                tags = tag_map.get(inst["id"], {})
                if tags:
                    display_instance_tags(inst, tags)
                else:
                    console.print(f"[dim]{inst['name']} ({inst['id']}): no tags found[/]")
                console.print()

    elif action == "copy_ip":
        if len(results) == 1:
            _copy(str(results[0].get("ip", "")), "IP")
        else:
            ip_choices = [
                questionary.Choice(f"{r['name']} — {r.get('ip', 'N/A')}", value=r.get("ip", ""))
                for r in results
            ]
            ip = prompt_go_back(ip_choices, "Select IP:", use_search_filter=True)
            if ip and ip != GO_BACK:
                _copy(str(ip), "IP")
    elif action == "csv_file":
        csv_content = export_instances_csv(results, show_account=True)
        filename = os.path.join(
            default_download_dir(),
            f"instances_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
        )
        try:
            with open(filename, "w", newline="", encoding="utf-8") as handle:
                handle.write(csv_content)
            console.print(f"[green]✓ Exported to {filename}[/]")
        except Exception as exc:
            console.print(f"[red]✗ Failed to write file: {exc}[/]")
    elif action == "csv_clip":
        if copy_to_clipboard(export_instances_csv(results, show_account=True)):
            console.print("[green]✓ CSV copied to clipboard.[/]")
        else:
            console.print("[yellow]⚠ Clipboard unavailable.[/]")

    return "menu"


def flow_refresh_cache(config: dict[str, Any]) -> str:
    build_cache(config)
    return "menu"


# ── Guided init & Settings ────────────────────────────────────────────────────


def flow_init_config(force: bool = False) -> dict[str, Any] | None:
    """Interactive first-run wizard creating ``~/.config/ssmbox/config.yaml``."""
    cfg_path = paths.config_file()
    if cfg_path.exists() and not force:
        if not questionary.confirm(
            f"Config already exists at {cfg_path}. Overwrite?",
            default=False,
        ).ask():
            return None

    available_profiles = get_profiles()
    selected_profiles: list[str] = []
    if available_profiles:
        picked = questionary.checkbox(
            "Select AWS profiles to index in the cache (space to toggle):",
            choices=[questionary.Choice(p, checked=True) for p in available_profiles],
        ).ask()
        if picked is None:
            return None
        selected_profiles = list(picked)
    else:
        raw = questionary.text(
            "No profiles found in ~/.aws. Enter comma-separated AWS profile names (or leave blank):"
        ).ask()
        if raw is None:
            return None
        selected_profiles = [p.strip() for p in raw.split(",") if p.strip()]

    default_reg = resolve_default_region()
    picked_regions = questionary.checkbox(
        "Select AWS regions to index (space to toggle):",
        choices=[questionary.Choice(r, checked=(r == default_reg)) for r in AWS_REGIONS],
    ).ask()
    if picked_regions is None:
        return None
    regions = list(picked_regions) or [default_reg]

    default_profile = selected_profiles[0] if selected_profiles else ""
    if len(selected_profiles) > 1:
        dp = questionary.select(
            "Default AWS profile:",
            choices=selected_profiles,
            default=default_profile,
        ).ask()
        if dp:
            default_profile = dp

    default_region = regions[0]
    if len(regions) > 1:
        dr = questionary.select(
            "Default AWS region:",
            choices=regions,
            default=default_region,
        ).ask()
        if dr:
            default_region = dr

    new_cfg: dict[str, Any] = {
        "default_profile": default_profile,
        "default_region": default_region,
        "profiles": selected_profiles,
        "regions": regions,
        "cache_expiry_days": 14,
        "ssm_plugin_url": DEFAULT_SSM_PLUGIN_URL,
    }
    if save_config(new_cfg):
        return new_cfg
    return None


def flow_edit_config(config: dict[str, Any]) -> dict[str, Any]:
    """Interactive config editor. Returns the (possibly updated) config dict."""
    while True:
        cur_profiles = ", ".join(config.get("profiles", [])) or "(auto from ~/.aws)"
        cur_regions = ", ".join(config.get("regions", [])) or "(none)"
        cur_default_profile = config.get("default_profile") or "(none)"
        cur_default_region = config.get("default_region") or "(none)"
        cur_expiry = config.get("cache_expiry_days", 14)
        cur_buckets = config.get("s3_buckets", {}) or {}
        bucket_summary = f"{len(cur_buckets)} configured" if cur_buckets else "(none)"
        grid = load_grid_config(config)
        grid_summary = f"max {grid['max_panes']} · terminal {grid['terminal']}"
        shell = load_shell_config(config)
        shell_summary = (
            f"{'keepalive ' + str(shell['keepalive_seconds']) + 's' if shell['keepalive'] else 'keepalive off'}"
            f"{' · auto-sudo' if shell['auto_sudo'] else ''}"
        )

        action = questionary.select(
            f"⚙  Settings ({paths.config_file()}):",
            choices=[
                questionary.Choice("← Back to main menu", value=GO_BACK),
                questionary.Choice(f"Cached profiles      [{cur_profiles}]", value="profiles"),
                questionary.Choice(f"Regions               [{cur_regions}]", value="regions"),
                questionary.Choice(f"Default profile       [{cur_default_profile}]", value="default_profile"),
                questionary.Choice(f"Default region        [{cur_default_region}]", value="default_region"),
                questionary.Choice(f"Cache expiry          [{cur_expiry} days]", value="cache_expiry"),
                questionary.Choice(f"S3 buckets            [{bucket_summary}]", value="s3_buckets"),
                questionary.Choice(f"Shell & keepalive     [{shell_summary}]", value="shell"),
                questionary.Choice(f"Grid                  [{grid_summary}]", value="grid"),
                questionary.Choice("Port forwarding presets", value="presets"),
                questionary.Choice("🧹 Clear history files", value="clear_history"),
            ],
        ).ask()

        if action is None or action == GO_BACK:
            return config

        if action == "profiles":
            config = _edit_profiles(config)
        elif action == "regions":
            config = _edit_regions(config)
        elif action == "default_profile":
            config = _edit_default_profile(config)
        elif action == "default_region":
            config = _edit_default_region(config)
        elif action == "cache_expiry":
            config = _edit_cache_expiry(config)
        elif action == "s3_buckets":
            config = _edit_s3_buckets(config)
        elif action == "shell":
            config = _edit_shell(config)
        elif action == "grid":
            config = _edit_grid(config)
        elif action == "presets":
            config = _edit_presets(config)
        elif action == "clear_history":
            config = _clear_history_files(config)


def _edit_profiles(config: dict[str, Any]) -> dict[str, Any]:
    available = get_profiles()
    if not available:
        console.print("[yellow]⚠ No AWS profiles found in ~/.aws.[/]")
        return config

    current = set(config.get("profiles", []))
    choices = [questionary.Choice(p, checked=(p in current)) for p in available]
    selected = questionary.checkbox(
        "Select profiles to include in cache (space to toggle):",
        choices=choices,
    ).ask()
    if selected is None:
        return config
    config["profiles"] = selected
    save_config(config)
    return config


def _edit_regions(config: dict[str, Any]) -> dict[str, Any]:
    current = set(config.get("regions", []))
    choices = [questionary.Choice(r, checked=(r in current)) for r in AWS_REGIONS]
    selected = questionary.checkbox("Select regions (space to toggle):", choices=choices).ask()
    if selected is None:
        return config
    if not selected:
        console.print("[yellow]⚠ At least one region is required. Keeping previous selection.[/]")
        return config
    config["regions"] = selected
    if config.get("default_region") not in selected:
        config["default_region"] = selected[0]
        console.print(f"[dim]Default region updated to {selected[0]}.[/]")
    save_config(config)
    return config


def _edit_default_profile(config: dict[str, Any]) -> dict[str, Any]:
    cached_profiles = config.get("profiles", [])
    available = cached_profiles if cached_profiles else get_profiles()
    if not available:
        console.print("[yellow]⚠ No profiles available.[/]")
        return config
    current = config.get("default_profile")
    selected = prompt_go_back(
        [questionary.Choice(p, value=p) for p in available],
        "Select default profile:",
        default=current if current in available else None,
    )
    if selected is None or selected == GO_BACK:
        return config
    config["default_profile"] = selected
    save_config(config)
    return config


def _edit_default_region(config: dict[str, Any]) -> dict[str, Any]:
    regions = config.get("regions") or [resolve_default_region(config)]
    current = config.get("default_region")
    selected = prompt_go_back(
        [questionary.Choice(r, value=r) for r in regions],
        "Select default region:",
        default=current if current in regions else None,
    )
    if selected is None or selected == GO_BACK:
        return config
    config["default_region"] = selected
    save_config(config)
    return config


def _edit_cache_expiry(config: dict[str, Any]) -> dict[str, Any]:
    current = config.get("cache_expiry_days", 14)
    choices = [questionary.Choice(f"{d} days", value=d) for d in CACHE_EXPIRY_OPTIONS]
    selected = prompt_go_back(
        choices,
        "Cache expiry:",
        default=current if current in CACHE_EXPIRY_OPTIONS else None,
    )
    if selected is None or selected == GO_BACK:
        return config
    config["cache_expiry_days"] = selected
    save_config(config)
    return config


def _edit_s3_buckets(config: dict[str, Any]) -> dict[str, Any]:
    buckets = dict(config.get("s3_buckets", {}) or {})
    profiles = config.get("profiles", []) or get_profiles()
    regions = config.get("regions") or [resolve_default_region(config)]

    while True:
        choices = [questionary.Choice("← Back", value=GO_BACK)]
        for key, bucket in sorted(buckets.items()):
            choices.append(questionary.Choice(f"✏  {key} → {bucket}", value=f"edit:{key}"))
        choices.append(questionary.Choice("➕ Add bucket for profile/region", value="add"))
        if buckets:
            choices.append(questionary.Choice("🗑  Remove a bucket", value="remove"))

        action = questionary.select("S3 Buckets (used for file transfers):", choices=choices).ask()
        if action is None or action == GO_BACK:
            return config

        if action == "add":
            available = [
                f"{p}/{r}" for p in profiles for r in regions if f"{p}/{r}" not in buckets
            ]
            if not available:
                console.print("[dim]All profile/region combinations are already configured.[/]")
                continue
            selected_key = prompt_go_back(
                [questionary.Choice(k, value=k) for k in available],
                "Select profile/region:",
            )
            if selected_key is None or selected_key == GO_BACK:
                continue
            p, r = selected_key.split("/", 1)
            bucket_name = pick_s3_bucket(p, r, f"S3 bucket for {selected_key}:")
            if bucket_name:
                buckets[selected_key] = bucket_name
                config["s3_buckets"] = buckets
                save_config(config)

        elif action == "remove":
            rm_choices = [questionary.Choice(f"{k} → {v}", value=k) for k, v in sorted(buckets.items())]
            to_remove = prompt_go_back(rm_choices, "Remove which bucket?")
            if to_remove and to_remove != GO_BACK:
                del buckets[to_remove]
                config["s3_buckets"] = buckets
                save_config(config)

        elif action.startswith("edit:"):
            key = action[5:]
            p, r = key.split("/", 1)
            new_val = pick_s3_bucket(p, r, f"Bucket for {key} (current: {buckets.get(key, '')})")
            if new_val and new_val != buckets.get(key):
                buckets[key] = new_val
                config["s3_buckets"] = buckets
                save_config(config)


def _edit_presets(config: dict[str, Any]) -> dict[str, Any]:
    while True:
        presets = load_port_presets()
        if not presets:
            console.print("[yellow]No port forwarding presets saved yet.[/]")
            return config
        choices = [questionary.Choice("← Back", value=GO_BACK)]
        for p in presets:
            host_label = f" ({p['remote_host']})" if p.get("remote_host") else ""
            choices.append(
                questionary.Choice(
                    f"🗑  Delete: {p['name']} [local:{p['local_port']} → remote:{p['remote_port']}{host_label}]",
                    value=p,
                )
            )
        action = questionary.select("Manage Port Presets:", choices=choices).ask()
        if action is None or action == GO_BACK:
            return config
        presets = [p for p in presets if p["name"] != action["name"]]
        save_port_presets(presets)
        console.print(f"[green]✓ Deleted preset '{action['name']}'.[/]")


def _clear_history_files(config: dict[str, Any]) -> dict[str, Any]:
    choices = [
        questionary.Choice("Search history", value="search"),
        questionary.Choice("Recent connections history", value="recent"),
        questionary.Choice("Favorites", value="favorites"),
        questionary.Choice("Recent grids", value="grids"),
    ]
    selected = questionary.checkbox(
        "Select what history files to clear (space to toggle):", choices=choices
    ).ask()
    if not selected:
        return config

    file_map = {
        "search": (paths.search_history_file(), "Search history"),
        "recent": (paths.history_file(), "Recent connections history"),
        "favorites": (paths.favorites_file(), "Favorites"),
        "grids": (paths.grid_history_file(), "Recent grids"),
    }
    for item in selected:
        target, label = file_map[item]
        if target.exists():
            target.unlink()
        console.print(f"[green]✓ {label} cleared.[/]")
    return config


def _edit_shell(config: dict[str, Any]) -> dict[str, Any]:
    while True:
        cur = load_shell_config(config)
        action = prompt_go_back(
            [
                questionary.Choice(
                    f"Keepalive & anti-TMOUT     [{'enabled' if cur['keepalive'] else 'disabled'}]",
                    value="keepalive",
                ),
                questionary.Choice(
                    f"Keepalive interval         [{cur['keepalive_seconds']}s]",
                    value="keepalive_seconds",
                ),
                questionary.Choice(
                    f"Auto 'sudo su' on Linux    [{'enabled' if cur['auto_sudo'] else 'disabled'}]",
                    value="auto_sudo",
                ),
            ],
            "Shell & Keepalive settings:",
        )
        if action is None or action == GO_BACK:
            return config
        shell = dict(config.get("shell") or {})
        if action in ("keepalive", "auto_sudo"):
            shell[action] = not cur[action]
        elif action == "keepalive_seconds":
            value = questionary.text(
                "Keepalive interval in seconds (10-600):",
                default=str(cur["keepalive_seconds"]),
                validate=lambda v: (v.strip().isdigit() and 10 <= int(v) <= 600) or "Enter 10-600",
            ).ask()
            if value is None:
                continue
            shell["keepalive_seconds"] = int(value)
        config["shell"] = shell
        save_config(config)


def _edit_grid(config: dict[str, Any]) -> dict[str, Any]:
    while True:
        cur = load_grid_config(config)
        action = prompt_go_back(
            [
                questionary.Choice(f"Max servers per grid       [{cur['max_panes']}]", value="max_panes"),
                questionary.Choice(f"Terminals for one server   [{cur['default_terminals']}]", value="default_terminals"),
                questionary.Choice(f"Terminal app               [{cur['terminal']}]", value="terminal"),
            ],
            "Grid settings:",
        )
        if action is None or action == GO_BACK:
            return config
        grid = dict(config.get("grid") or {})
        if action == "terminal":
            picked = prompt_go_back(
                [questionary.Choice(t, value=t) for t in GRID_TERMINALS],
                "Terminal app for grids (auto = best available):",
                default=cur["terminal"] if cur["terminal"] in GRID_TERMINALS else None,
            )
            if picked is None or picked == GO_BACK:
                continue
            grid["terminal"] = picked
        else:
            upper = 24 if action == "max_panes" else cur["max_panes"]
            value = questionary.text(
                f"New value (1-{upper}):",
                default=str(cur[action]),
                validate=lambda v, upper=upper: (v.strip().isdigit() and 1 <= int(v) <= upper)
                or f"Enter 1-{upper}",
            ).ask()
            if value is None:
                continue
            grid[action] = int(value)
        config["grid"] = grid
        save_config(config)


def flow_connect_grid(config: dict[str, Any]) -> str:
    """Main-menu entry for the grid builder."""
    return flow_grid(config)
