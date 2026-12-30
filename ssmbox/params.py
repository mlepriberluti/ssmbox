"""AWS SSM Parameter Store CRUD helpers and interactive browser."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timezone
from typing import Any

import questionary
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ssmbox.aws import get_profiles, make_client, validate_credentials
from ssmbox.config import resolve_default_region
from ssmbox.constants import GO_BACK, console
from ssmbox.helpers import copy_to_clipboard, prompt_go_back

VALID_PARAM_TYPES = ("String", "StringList", "SecureString")


@dataclass
class Parameter:
    name: str
    param_type: str
    value: str
    version: int
    arn: str = ""
    last_modified: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "type": self.param_type,
            "value": self.value,
            "version": self.version,
        }
        if self.arn:
            data["arn"] = self.arn
        if self.last_modified:
            data["last_modified_date"] = self.last_modified
        return data


@dataclass
class PutParameterResult:
    name: str
    version: int
    tier: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "version": self.version}
        if self.tier:
            data["tier"] = self.tier
        return data


def _format_param_time(dt: Any) -> str:
    if not dt:
        return ""
    if hasattr(dt, "astimezone"):
        return str(dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
    return str(dt)


def _parse_param(raw: dict[str, Any]) -> Parameter:
    return Parameter(
        name=raw.get("Name", ""),
        param_type=raw.get("Type", ""),
        value=raw.get("Value", ""),
        version=int(raw.get("Version", 0)),
        arn=raw.get("ARN", ""),
        last_modified=_format_param_time(raw.get("LastModifiedDate")),
    )


def _is_already_exists_error(exc: BaseException) -> bool:
    if type(exc).__name__ == "ParameterAlreadyExists":
        return True
    response = getattr(exc, "response", None) or {}
    code = (response.get("Error") or {}).get("Code", "")
    return code == "ParameterAlreadyExists"


def get_parameter(session: Any, region: str, name: str, decrypt: bool = True) -> Parameter:
    """Fetch a single SSM parameter, decrypting ``SecureString`` values by default."""
    ssm = make_client(session, "ssm", region_name=region)
    resp = ssm.get_parameter(Name=name, WithDecryption=bool(decrypt))
    return _parse_param(resp["Parameter"])


def list_parameters(
    session: Any,
    region: str,
    path: str,
    recursive: bool = False,
    decrypt: bool = True,
) -> list[Parameter]:
    """List all SSM parameters under ``path`` (paginated, sorted by name)."""
    ssm = make_client(session, "ssm", region_name=region)
    params: list[Parameter] = []
    next_token = None
    while True:
        kwargs: dict[str, Any] = {
            "Path": path,
            "Recursive": bool(recursive),
            "WithDecryption": bool(decrypt),
        }
        if next_token:
            kwargs["NextToken"] = next_token
        resp = ssm.get_parameters_by_path(**kwargs)
        for item in resp.get("Parameters", []):
            params.append(_parse_param(item))
        next_token = resp.get("NextToken")
        if not next_token:
            break
    params.sort(key=lambda p: p.name.lower())
    return params


def put_parameter(
    session: Any,
    region: str,
    name: str,
    value: str,
    param_type: str = "String",
    overwrite: bool = False,
) -> PutParameterResult:
    """Create or update an SSM parameter. Raises ``FileExistsError`` if it exists without overwrite."""
    if param_type not in VALID_PARAM_TYPES:
        raise ValueError(
            f"invalid parameter type {param_type!r}: expected one of {', '.join(VALID_PARAM_TYPES)}"
        )
    ssm = make_client(session, "ssm", region_name=region)
    try:
        resp = ssm.put_parameter(
            Name=name,
            Value=value,
            Type=param_type,
            Overwrite=bool(overwrite),
        )
    except Exception as exc:
        if _is_already_exists_error(exc):
            raise FileExistsError(
                f"parameter {name!r} already exists — use --overwrite to update it"
            ) from exc
        raise
    return PutParameterResult(
        name=name,
        version=int(resp.get("Version", 1)),
        tier=resp.get("Tier", ""),
    )


def delete_parameter(session: Any, region: str, name: str) -> None:
    """Permanently delete an SSM parameter."""
    ssm = make_client(session, "ssm", region_name=region)
    ssm.delete_parameter(Name=name)


def parameters_table(params: list[Parameter]) -> Table:
    """Build a Rich table of parameters (metadata only — SecureString values are not listed)."""
    table = Table(show_lines=False, pad_edge=True, box=None)
    table.add_column("Name", style="green")
    table.add_column("Type", style="cyan")
    table.add_column("Version", style="yellow", justify="right")
    table.add_column("Last Modified (UTC)", style="dim")
    for p in params:
        type_style = "magenta" if p.param_type == "SecureString" else "cyan"
        table.add_row(Text(p.name), Text(p.param_type, style=type_style), str(p.version), p.last_modified)
    return table


def display_parameter_panel(param: Parameter) -> None:
    """Display full metadata + decrypted value for a single parameter."""
    meta = Table(show_header=False, box=None, pad_edge=False)
    meta.add_column("Key", style="cyan", width=15)
    meta.add_column("Value", style="white")
    meta.add_row("Name", Text(param.name, style="bold green"))
    meta.add_row("Type", Text(param.param_type))
    meta.add_row("Version", str(param.version))
    if param.last_modified:
        meta.add_row("Last Modified", f"{param.last_modified} UTC")
    if param.arn:
        meta.add_row("ARN", Text(param.arn, style="dim"))
    meta.add_row("Value", Text(param.value))
    console.print()
    console.print(Panel(meta, title="[cyan]🔑 SSM Parameter[/]", border_style="cyan", padding=(0, 2)))


def _pick_profile_and_region(config: dict[str, Any]) -> tuple[str | None, str | None]:
    profiles = config.get("profiles") or list(get_profiles())
    if not profiles:
        console.print("[yellow]⚠ No AWS profiles configured or found in ~/.aws.[/]")
        return None, None
    default_profile = config.get("default_profile")
    profile = prompt_go_back(
        [questionary.Choice(p, value=p) for p in profiles],
        "Select AWS profile for Parameter Store:",
        default=default_profile if default_profile in profiles else profiles[0],
    )
    if not profile or profile == GO_BACK:
        return None, None

    regions = config.get("regions") or [resolve_default_region(config)]
    default_region = resolve_default_region(config)
    region = prompt_go_back(
        [questionary.Choice(r, value=r) for r in regions],
        "Select AWS region:",
        default=default_region if default_region in regions else regions[0],
    )
    if not region or region == GO_BACK:
        return None, None
    return str(profile), str(region)


def _parameter_action_menu(session: Any, region: str, param: Parameter) -> None:
    display_parameter_panel(param)
    action = prompt_go_back(
        [
            questionary.Choice("📋 Copy value to clipboard", value="copy"),
            questionary.Choice("✏  Update value", value="edit"),
            questionary.Choice("🗑  Delete parameter", value="delete"),
        ],
        "Parameter action:",
    )
    if not action or action == GO_BACK:
        return
    if action == "copy":
        if copy_to_clipboard(param.value):
            console.print("[green]✓ Parameter value copied to clipboard.[/]")
        else:
            console.print("[yellow]⚠ Clipboard unavailable.[/]")
    elif action == "edit":
        new_val = questionary.text(f"New value for {param.name}:").ask()
        if new_val is None:
            return
        try:
            res = put_parameter(
                session,
                region,
                param.name,
                new_val,
                param_type=param.param_type or "String",
                overwrite=True,
            )
            console.print(f"[green]✓ Updated {res.name} (version {res.version}).[/]")
        except Exception as exc:
            console.print(f"[red]✗ Failed to update parameter: {exc}[/]")
    elif action == "delete":
        if questionary.confirm(f"Permanently delete '{param.name}'?", default=False).ask():
            try:
                delete_parameter(session, region, param.name)
                console.print(f"[green]✓ Deleted {param.name}.[/]")
            except Exception as exc:
                console.print(f"[red]✗ Failed to delete parameter: {exc}[/]")


def flow_parameter_store(config: dict[str, Any]) -> str:
    """Interactive Parameter Store browser."""
    profile, region = _pick_profile_and_region(config)
    if not profile or not region:
        return "menu"

    session = validate_credentials(profile, region)
    if session is None:
        return "menu"

    while True:
        console.print(f"\n[dim]Parameter Store — [magenta]{profile}[/] / [cyan]{region}[/][/]")
        action = prompt_go_back(
            [
                questionary.Choice("📂 List / browse parameters by path", value="list"),
                questionary.Choice("🔍 Get single parameter by name", value="get"),
                questionary.Choice("➕ Create / update parameter", value="put"),
                questionary.Choice("🗑  Delete parameter by name", value="delete"),
                questionary.Choice("🔀 Switch profile / region", value="switch"),
            ],
            "Parameter Store:",
        )
        if not action or action == GO_BACK:
            return "menu"

        if action == "switch":
            new_p, new_r = _pick_profile_and_region(config)
            if not new_p or not new_r:
                continue
            new_sess = validate_credentials(new_p, new_r)
            if new_sess is not None:
                profile, region, session = new_p, new_r, new_sess
            continue

        if action == "list":
            path = questionary.text("Path prefix:", default="/").ask()
            if not path:
                continue
            recursive = questionary.confirm("Include sub-paths recursively?", default=True).ask()
            if recursive is None:
                continue
            try:
                with console.status(f"[cyan]Listing parameters under {path}…[/]"):
                    params = list_parameters(session, region, path.strip(), recursive=recursive)
            except Exception as exc:
                console.print(f"[red]✗ Failed to list parameters: {exc}[/]")
                continue
            if not params:
                console.print(f"[yellow]⚠ No parameters found under '{path}'.[/]")
                continue
            console.print()
            console.print(parameters_table(params))
            console.print(f"\n[dim]{len(params)} parameter(s) found.[/]")
            picked = prompt_go_back(
                [questionary.Choice(f"{p.name}  [{p.param_type}, v{p.version}]", value=p) for p in params],
                "Inspect a parameter:",
                use_search_filter=True,
            )
            if picked and picked != GO_BACK:
                _parameter_action_menu(session, region, picked)

        elif action == "get":
            name = questionary.text("Parameter name (e.g. /app/prod/DB_PASS):").ask()
            if not name or not name.strip():
                continue
            try:
                with console.status(f"[cyan]Fetching {name.strip()}…[/]"):
                    param = get_parameter(session, region, name.strip())
                _parameter_action_menu(session, region, param)
            except Exception as exc:
                console.print(f"[red]✗ Failed to fetch parameter: {exc}[/]")

        elif action == "put":
            name = questionary.text("Parameter name:").ask()
            if not name or not name.strip():
                continue
            param_type = prompt_go_back(
                [questionary.Choice(t, value=t) for t in VALID_PARAM_TYPES],
                "Parameter type:",
                default="String",
            )
            if not param_type or param_type == GO_BACK:
                continue
            value = questionary.text("Parameter value:").ask()
            if value is None:
                continue
            try:
                res = put_parameter(
                    session, region, name.strip(), value, param_type=param_type, overwrite=False
                )
                console.print(f"[green]✓ Saved {res.name} (version {res.version}).[/]")
            except FileExistsError:
                if questionary.confirm(f"'{name.strip()}' already exists. Overwrite?", default=False).ask():
                    try:
                        res = put_parameter(
                            session, region, name.strip(), value, param_type=param_type, overwrite=True
                        )
                        console.print(f"[green]✓ Updated {res.name} (version {res.version}).[/]")
                    except Exception as exc:
                        console.print(f"[red]✗ Failed to update parameter: {exc}[/]")
            except Exception as exc:
                console.print(f"[red]✗ Failed to save parameter: {exc}[/]")

        elif action == "delete":
            name = questionary.text("Parameter name to delete:").ask()
            if not name or not name.strip():
                continue
            if questionary.confirm(f"Permanently delete '{name.strip()}'?", default=False).ask():
                try:
                    delete_parameter(session, region, name.strip())
                    console.print(f"[green]✓ Deleted {name.strip()}.[/]")
                except Exception as exc:
                    console.print(f"[red]✗ Failed to delete parameter: {exc}[/]")
