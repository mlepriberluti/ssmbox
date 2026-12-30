"""Grid builder: collect servers across one or more searches and open them tiled."""

from __future__ import annotations

from typing import Any

import questionary

from ssmbox.aws import validate_credentials
from ssmbox.cache import load_cache
from ssmbox.config import load_grid_config, load_grid_history, save_grid_history
from ssmbox.constants import GO_BACK, MAX_TABLE_PREVIEW_ROWS, console
from ssmbox.helpers import instance_label, instance_table, sort_instances
from ssmbox.search import print_term_summary, prompt_search, resolve_terms
from ssmbox.terminals import multi_connect

PICKER_INSTRUCTION = "(space toggle · type to filter · ctrl-a all/none · enter done)"


# ── Pure selection logic ──────────────────────────────────────────────────────


def merge_selection(
    selection: list[dict[str, Any]],
    shown: list[dict[str, Any]],
    ticked_ids: list[str],
) -> list[dict[str, Any]]:
    """Apply a picker result to the current selection.

    Servers shown keep/lose their place according to ``ticked_ids``; servers
    selected earlier and not shown remain untouched.
    """
    shown_ids = {i["id"] for i in shown}
    ticked = set(ticked_ids)
    kept = [i for i in selection if i["id"] not in shown_ids or i["id"] in ticked]
    kept_ids = {i["id"] for i in kept}
    added = [i for i in shown if i["id"] in ticked and i["id"] not in kept_ids]
    return kept + added


def summarize_names(instances: list[dict[str, Any]], limit: int = 3) -> str:
    names = [str(i.get("name") or i.get("id") or "?") for i in instances]
    if len(names) <= limit:
        return ", ".join(names)
    return f"{', '.join(names[:limit])} +{len(names) - limit} more"


def refresh_from_cache(instances: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Swap saved instance snapshots for current cache entries (fresh IP/state)."""
    cache = load_cache() or {}
    current: dict[str, dict[str, Any]] = {}
    for profile, regions in (cache.get("instances") or {}).items():
        for region, insts in regions.items():
            for inst in insts:
                current[inst["id"]] = {**inst, "profile": profile, "region": region}
    return [current.get(i["id"], i) for i in instances]


def last_grid() -> tuple[list[dict[str, Any]], int | None] | None:
    """Return ``(instances, terminals)`` of the most recent grid, or ``None``."""
    history = load_grid_history()
    if not history:
        return None
    entry = history[0]
    instances = [
        {**s.get("instance", {}), "profile": s.get("profile"), "region": s.get("region")}
        for s in entry.get("servers", [])
        if s.get("instance", {}).get("id") and s.get("profile") and s.get("region")
    ]
    if not instances:
        return None
    return instances, entry.get("terminals")


# ── Interactive steps ─────────────────────────────────────────────────────────


def _pick(
    selection: list[dict[str, Any]],
    shown: list[dict[str, Any]],
    preselect: bool,
) -> list[dict[str, Any]]:
    shown = sort_instances(shown)
    selected_ids = {i["id"] for i in selection}
    choices = [
        questionary.Choice(
            instance_label(inst, show_profile=True),
            value=inst["id"],
            checked=preselect or inst["id"] in selected_ids,
        )
        for inst in shown
    ]
    ticked = questionary.checkbox(
        f"Pick servers for the grid ({len(shown)} found):",
        choices=choices,
        use_search_filter=True,
        use_jk_keys=False,
        instruction=PICKER_INSTRUCTION,
    ).ask()
    if ticked is None:
        return selection
    return merge_selection(selection, shown, ticked)


def _search_and_pick(
    config: dict[str, Any],
    selection: list[dict[str, Any]],
    query: str | None = None,
    profile: str | None = None,
    region: str | None = None,
) -> list[dict[str, Any]]:
    if query is None:
        query = prompt_search("Find servers to add:")
        if query is None:
            return selection
    res = resolve_terms(config, query, profile_filter=profile, region_filter=region)
    print_term_summary(res)
    if not res.instances:
        console.print(f"[yellow]⚠ Nothing matched '{query}'.[/]")
        return selection
    return _pick(selection, res.instances, preselect=bool(res.terms))


def _edit(selection: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not selection:
        return selection
    choices = [questionary.Choice(instance_label(i), value=i["id"], checked=True) for i in selection]
    ticked = questionary.checkbox(
        "Untick servers to remove them:",
        choices=choices,
        use_search_filter=True,
        use_jk_keys=False,
        instruction=PICKER_INSTRUCTION,
    ).ask()
    if ticked is None:
        return selection
    keep = set(ticked)
    return [i for i in selection if i["id"] in keep]


def _ask_terminal_count(inst: dict[str, Any], max_panes: int, default: int) -> int | None:
    def _valid(v: str) -> bool | str:
        val = (v or "").strip()
        if val.isdigit() and 1 <= int(val) <= max_panes:
            return True
        return f"Enter a number from 1 to {max_panes}"

    answer = questionary.text(
        f"How many terminals to {inst.get('name', inst['id'])}?",
        default=str(default),
        validate=_valid,
    ).ask()
    return int(answer.strip()) if answer else None


def _connect(
    config: dict[str, Any],
    selection: list[dict[str, Any]],
    gcfg: dict[str, Any],
    terminals: int | None = None,
) -> bool:
    max_panes = gcfg["max_panes"]
    targets = list(selection)
    count = None
    if len(selection) == 1:
        count = _ask_terminal_count(selection[0], max_panes, terminals or gcfg["default_terminals"])
        if count is None:
            return False
        targets = [selection[0]] * count

    pairs = sorted({(i["profile"], i["region"]) for i in selection})
    console.print("[cyan]Validating credentials before opening the grid…[/]")
    for p, r in pairs:
        if validate_credentials(p, r) is None:
            console.print(f"[red]✗ Credential validation failed for {p}/{r}. Grid not opened.[/]")
            return False

    save_grid_history(selection, terminals=count)
    multi_connect(targets, config=config)
    return True


def _show_selection(selection: list[dict[str, Any]], max_panes: int) -> None:
    console.print()
    if not selection:
        console.print("[dim]Grid selection is empty.[/]")
        return
    over = len(selection) > max_panes
    style = "red" if over else "cyan"
    console.print(f"[bold {style}]Grid selection — {len(selection)}/{max_panes} server(s)[/]")
    if len(selection) > MAX_TABLE_PREVIEW_ROWS:
        console.print(
            instance_table(selection, show_account=True, max_rows=MAX_TABLE_PREVIEW_ROWS)
        )
        console.print(
            f"[dim]Showing first {MAX_TABLE_PREVIEW_ROWS} of {len(selection)} selected servers.[/]"
        )
    else:
        console.print(instance_table(selection, show_account=True))
    if over:
        console.print(f"[red]Too many servers for one grid (max {max_panes}) — edit the selection.[/]")


def _menu(selection: list[dict[str, Any]], max_panes: int) -> Any:
    n = len(selection)
    choices = []
    default = None
    if n == 0:
        choices.append(questionary.Choice("🚀 Connect", value="connect", disabled="select at least one server"))
    elif n > max_panes:
        choices.append(
            questionary.Choice(
                f"🚀 Connect to {n} servers",
                value="connect",
                disabled=f"max {max_panes} — edit the selection",
            )
        )
        default = "edit"
    elif n == 1:
        choices.append(
            questionary.Choice(
                f"🚀 Connect — several terminals to {selection[0].get('name', '?')}",
                value="connect",
            )
        )
        default = "connect"
    else:
        choices.append(questionary.Choice(f"🚀 Connect to {n} servers", value="connect"))
        default = "connect"
    choices.append(questionary.Choice("➕ Search & add servers", value="add"))
    if n:
        choices.append(questionary.Choice("✏  Edit selection", value="edit"))
        choices.append(questionary.Choice("🧹 Clear selection", value="clear"))
    choices.append(questionary.Choice("← Back", value=GO_BACK))
    return questionary.select("Grid:", choices=choices, default=default or "add").ask()


def flow_grid(
    config: dict[str, Any],
    seed: list[dict[str, Any]] | None = None,
    query: str | None = None,
    candidates: list[dict[str, Any]] | None = None,
    terminals: int | None = None,
    profile: str | None = None,
    region: str | None = None,
) -> str:
    """Interactive grid builder."""
    gcfg = load_grid_config(config)
    max_panes = gcfg["max_panes"]
    selection = list({i["id"]: i for i in (seed or [])}.values())

    if candidates is not None:
        selection = _pick(selection, candidates, preselect=True)
    elif query is not None:
        selection = _search_and_pick(config, selection, query, profile, region)
    elif not selection:
        selection = _search_and_pick(config, selection, None, profile, region)
    if not selection:
        return "menu"

    while True:
        _show_selection(selection, max_panes)
        action = _menu(selection, max_panes)
        if action is None or action == GO_BACK:
            return "menu"
        if action == "connect":
            if _connect(config, selection, gcfg, terminals):
                return "menu"
        elif action == "add":
            selection = _search_and_pick(config, selection, None, profile, region)
        elif action == "edit":
            selection = _edit(selection)
        elif action == "clear":
            selection = []


def flow_last_grid(config: dict[str, Any]) -> str:
    found = last_grid()
    if not found:
        console.print("[yellow]⚠ No previous grid.[/]")
        return "menu"
    instances, terminals = found
    return flow_grid(config, seed=refresh_from_cache(instances), terminals=terminals)
