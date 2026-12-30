"""Active AWS SSM Sessions viewer and terminator across profiles and regions."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

import questionary
from rich.table import Table
from rich.text import Text

from ssmbox.aws import create_session, get_profiles, is_auth_error, make_client, try_sso_login
from ssmbox.cache import load_cache
from ssmbox.config import resolve_default_region
from ssmbox.constants import GO_BACK, console
from ssmbox.helpers import format_relative_time, prompt_go_back


@dataclass
class ActiveSession:
    session_id: str
    target: str
    target_name: str
    profile: str
    region: str
    status: str
    owner: str
    document_name: str
    start_date: str
    details: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "session_id": self.session_id,
            "target": self.target,
            "target_name": self.target_name,
            "profile": self.profile,
            "region": self.region,
            "status": self.status,
            "owner": self.owner,
            "document_name": self.document_name,
            "start_date": self.start_date,
        }
        if self.details:
            data["details"] = self.details
        return data


def _cache_name_index() -> dict[str, str]:
    """Map cached instance_id -> Name tag for quick session target enrichment."""
    cache = load_cache() or {}
    mapping: dict[str, str] = {}
    for regions in (cache.get("instances") or {}).values():
        for insts in regions.values():
            for inst in insts:
                iid = inst.get("id")
                name = inst.get("name")
                if iid and name and name != "N/A":
                    mapping[iid] = str(name)
    return mapping


def _short_owner(owner_arn: str) -> str:
    """Turn an STS/IAM ARN into a compact label (e.g. ``alice@example.com`` or role session)."""
    if not owner_arn:
        return ""
    if "/" in owner_arn:
        parts = owner_arn.split("/")
        return parts[-1] if parts[-1] else owner_arn
    return owner_arn


def _format_iso(dt: Any) -> str:
    if not dt:
        return ""
    if hasattr(dt, "isoformat"):
        return str(dt.isoformat())
    return str(dt)


def list_active_sessions(
    config: dict[str, Any],
    profile_filter: str | None = None,
    region_filter: str | None = None,
    target_filter: str | None = None,
    show_status: bool = True,
    session_factory: Any = None,
) -> tuple[list[ActiveSession], list[str]]:
    """List all Active SSM sessions across configured (or filtered) profiles and regions."""
    configured_profiles = config.get("profiles", [])
    configured_regions = config.get("regions") or [resolve_default_region(config)]

    if profile_filter and profile_filter != "__ALL__":
        profiles = [profile_filter]
    else:
        profiles = list(configured_profiles) if configured_profiles else list(get_profiles())

    regions = [region_filter] if region_filter else list(configured_regions)
    targets = [(p, r) for p in profiles for r in regions]
    if not targets:
        return [], []

    name_index = _cache_name_index()
    make_sess = session_factory or create_session

    def _query_one(profile: str, region: str) -> tuple[list[ActiveSession], str | None]:
        def _fetch(sess: Any) -> list[ActiveSession]:
            ssm = make_client(sess, "ssm", region_name=region)
            items: list[ActiveSession] = []
            next_token = None
            while True:
                kwargs: dict[str, Any] = {"State": "Active"}
                if next_token:
                    kwargs["NextToken"] = next_token
                resp = ssm.describe_sessions(**kwargs)
                for raw in resp.get("Sessions", []):
                    tgt = raw.get("Target", "")
                    items.append(
                        ActiveSession(
                            session_id=raw.get("SessionId", ""),
                            target=tgt,
                            target_name=name_index.get(tgt, ""),
                            profile=profile,
                            region=region,
                            status=raw.get("Status", "Active"),
                            owner=raw.get("Owner", ""),
                            document_name=raw.get("DocumentName", "") or "Standard_Stream",
                            start_date=_format_iso(raw.get("StartDate")),
                            details=raw.get("Details", ""),
                        )
                    )
                next_token = resp.get("NextToken")
                if not next_token:
                    break
            return items

        try:
            return _fetch(make_sess(profile_name=profile, region_name=region)), None
        except Exception as exc:
            if session_factory is None and is_auth_error(exc) and try_sso_login(profile):
                try:
                    return _fetch(make_sess(profile_name=profile, region_name=region)), None
                except Exception as retry_exc:
                    return [], f"{profile}/{region}: {retry_exc}"
            return [], f"{profile}/{region}: {exc}"

    sessions: list[ActiveSession] = []
    errors: list[str] = []

    def _run() -> None:
        with ThreadPoolExecutor(max_workers=min(16, max(1, len(targets)))) as executor:
            futures = [executor.submit(_query_one, p, r) for p, r in targets]
            for fut in as_completed(futures):
                found, err = fut.result()
                if found:
                    sessions.extend(found)
                if err:
                    errors.append(err)

    if show_status:
        with console.status(f"[cyan]Checking active SSM sessions across {len(targets)} target(s)…[/]"):
            _run()
    else:
        _run()

    if target_filter:
        q = target_filter.strip().lower()
        sessions = [
            s
            for s in sessions
            if q in s.target.lower() or q in s.target_name.lower() or q in s.session_id.lower()
        ]

    sessions.sort(key=lambda s: s.start_date, reverse=True)
    return sessions, sorted(errors)


def terminate_active_session(
    profile: str,
    region: str,
    session_id: str,
    session: Any = None,
) -> str:
    """Terminate a specific SSM session ID in ``(profile, region)``."""
    sess = session or create_session(profile_name=profile, region_name=region)
    ssm = make_client(sess, "ssm", region_name=region)
    resp = ssm.terminate_session(SessionId=session_id)
    return str(resp.get("SessionId", session_id))


def find_and_terminate_session(
    config: dict[str, Any],
    session_id: str,
    profile_filter: str | None = None,
    region_filter: str | None = None,
    session_factory: Any = None,
) -> tuple[str, str, str]:
    """Terminate ``session_id``, auto-locating its ``(profile, region)`` if omitted."""
    if profile_filter and region_filter:
        sess = (session_factory or create_session)(
            profile_name=profile_filter, region_name=region_filter
        )
        terminated_id = terminate_active_session(profile_filter, region_filter, session_id, session=sess)
        return profile_filter, region_filter, terminated_id

    active, _ = list_active_sessions(
        config,
        profile_filter=profile_filter,
        region_filter=region_filter,
        show_status=False,
        session_factory=session_factory,
    )
    match = next((s for s in active if s.session_id == session_id), None)
    if match is None:
        raise LookupError(f"active session {session_id!r} not found")
    sess = (session_factory or create_session)(profile_name=match.profile, region_name=match.region)
    terminated_id = terminate_active_session(match.profile, match.region, match.session_id, session=sess)
    return match.profile, match.region, terminated_id


def sessions_table(sessions: list[ActiveSession]) -> Table:
    """Build a Rich table of active SSM sessions."""
    table = Table(show_lines=False, pad_edge=True, box=None)
    table.add_column("Profile", style="magenta")
    table.add_column("Region", style="cyan")
    table.add_column("Session ID", style="yellow")
    table.add_column("Target", style="green")
    table.add_column("Document", style="white")
    table.add_column("Owner", style="dim")
    table.add_column("Started", style="dim")

    for s in sessions:
        target_label = f"{s.target_name} ({s.target})" if s.target_name else s.target
        started = format_relative_time(s.start_date) or s.start_date[:19]
        table.add_row(
            Text(s.profile),
            Text(s.region),
            Text(s.session_id),
            Text(target_label),
            Text(s.document_name),
            Text(_short_owner(s.owner)),
            Text(started),
        )
    return table


def flow_active_sessions(config: dict[str, Any]) -> str:
    """Interactive flow to inspect and terminate active SSM sessions."""
    while True:
        sessions, errors = list_active_sessions(config)
        if errors:
            console.print(f"[yellow]⚠ Could not query {len(errors)} target(s): {', '.join(errors[:3])}[/]")
        if not sessions:
            console.print("\n[green]✓ No active SSM sessions found.[/]")
            return "menu"

        console.print()
        console.print(sessions_table(sessions))
        console.print(f"\n[dim]{len(sessions)} active session(s).[/]")

        action = prompt_go_back(
            [
                questionary.Choice("🛑 Terminate session(s)", value="terminate"),
                questionary.Choice("🔄 Refresh list", value="refresh"),
            ],
            "Active SSM Sessions:",
        )
        if not action or action == GO_BACK:
            return "menu"
        if action == "refresh":
            continue

        choices = []
        for s in sessions:
            tgt = f"{s.target_name} ({s.target})" if s.target_name else s.target
            age = format_relative_time(s.start_date)
            choices.append(
                questionary.Choice(
                    f"[{s.profile}/{s.region}] {s.session_id} — {tgt} ({s.document_name}, {age})",
                    value=s,
                )
            )
        picked = questionary.checkbox(
            "Select session(s) to terminate (space to toggle):",
            choices=choices,
            use_search_filter=True,
            use_jk_keys=False,
        ).ask()
        if not picked:
            continue
        if not questionary.confirm(f"Terminate {len(picked)} active session(s)?", default=False).ask():
            continue

        for s in picked:
            try:
                terminate_active_session(s.profile, s.region, s.session_id)
                console.print(f"[green]✓ Terminated {s.session_id} ({s.profile}/{s.region}).[/]")
            except Exception as exc:
                console.print(f"[red]✗ Failed to terminate {s.session_id}: {exc}[/]")
