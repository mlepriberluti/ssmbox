"""Shared formatting, filtering, Rich table rendering, and CLI check helpers."""

from __future__ import annotations

import csv
import io
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any

import questionary
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ssmbox.constants import DEFAULT_SSM_PLUGIN_URL, GO_BACK, STATE_STYLES, console


def default_download_dir() -> str:
    """Return ``~/Downloads`` when present, otherwise ``~``."""
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    return downloads if os.path.isdir(downloads) else os.path.expanduser("~")


def format_size(bytes_size: float) -> str:
    """Format a byte count into a human-readable string."""
    size = float(bytes_size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} PB"


def prompt_go_back(choices: list[Any], message: str, **kwargs: Any) -> Any:
    """Wrap ``questionary.select`` with a ``← Back`` sentinel at the top."""
    back_choice = questionary.Choice("← Back", value=GO_BACK)
    all_choices = [back_choice, *choices]
    if kwargs.get("use_search_filter"):
        kwargs["use_jk_keys"] = False
    return questionary.select(message, choices=all_choices, **kwargs).ask()


def format_relative_time(iso_str: str | None) -> str:
    """Format an ISO timestamp as a human-friendly relative time string."""
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - dt
        total_seconds = int(delta.total_seconds())
        if total_seconds < 0:
            return "future"
        if total_seconds < 60:
            return "just now"
        if total_seconds < 3600:
            return f"{total_seconds // 60}m ago"
        if total_seconds < 86400:
            return f"{total_seconds // 3600}h ago"
        if delta.days < 90:
            return f"{delta.days}d ago"
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return ""


def detect_platform(inst: dict[str, Any] | None) -> str:
    """Detect instance platform. Returns ``'Windows'``, ``'Linux'``, or ``''``."""
    data = inst or {}
    p = str(data.get("platform") or "")
    if p:
        p_lower = p.lower()
        if "win" in p_lower:
            return "Windows"
        if any(
            kw in p_lower
            for kw in ("linux", "unix", "ubuntu", "rhel", "centos", "debian", "rocky", "suse")
        ):
            return "Linux"
        return p

    tags = data.get("tags") or {}
    if isinstance(tags, dict):
        for tag_key, tag_val in tags.items():
            k_lower = str(tag_key).lower()
            v_lower = str(tag_val).lower()
            if "osfamily" in k_lower or "ossubfamily" in k_lower:
                if "windows" in v_lower or "win" in v_lower:
                    return "Windows"
                if "linux" in v_lower:
                    return "Linux"

    name = str(data.get("name") or "").lower()
    for kw in ("win", "windows", "rdp", "iis", "mssql", "sqlserver"):
        if kw in name:
            return "Windows"
    for kw in ("linux", "ubuntu", "debian", "centos", "redhat", "rhel", "amzn", "rocky"):
        if kw in name:
            return "Linux"

    return ""


def platform_icon(inst: dict[str, Any] | None) -> str:
    """Return a platform icon based on detected OS."""
    plat = detect_platform(inst)
    if plat == "Windows":
        return "\U0001fa9f"
    if plat == "Linux":
        return "\U0001f427"
    return "\U0001f4bb"


def normalize_platform(value: str | None) -> str:
    """Map an SSM/EC2 platform string to ``'Windows'``, ``'Linux'``, the raw value, or ``''``."""
    if not value:
        return ""
    lower = value.lower()
    if "win" in lower:
        return "Windows"
    if "linux" in lower or "unix" in lower:
        return "Linux"
    return value


def state_styled(state: str | None) -> Text:
    """Return a Rich Text with color based on instance state."""
    text = state or ""
    style = STATE_STYLES.get(text, "dim")
    return Text(text, style=style)


def state_emoji(state: str | None) -> str:
    """Return a colored circle emoji based on instance state."""
    if state == "running":
        return "🟢"
    if state in ("stopped", "terminated"):
        return "🔴"
    return "🟡"


def get_env_tag(inst: dict[str, Any] | None) -> str:
    """Extract environment from tags (``Environment``/``Env``) or common naming patterns."""
    data = inst or {}
    tags = data.get("tags") or {}
    if isinstance(tags, dict):
        for key in ("Environment", "environment", "Env", "env"):
            if key in tags and tags[key] is not None:
                return str(tags[key])
    name = str(data.get("name") or "").lower()
    for env in (
        "prod",
        "production",
        "staging",
        "stg",
        "dev",
        "development",
        "uat",
        "test",
        "sandbox",
    ):
        if f"-{env}-" in name or name.endswith(f"-{env}") or name.startswith(f"{env}-"):
            return env
    return ""


def sort_instances(instances: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        instances,
        key=lambda i: (
            get_env_tag(i).lower(),
            str(i.get("name") or "").lower(),
            str(i.get("id") or ""),
        ),
    )


def instance_label(inst: dict[str, Any], show_profile: bool = True) -> str:
    """One-line label used in interactive server pickers."""
    env = get_env_tag(inst).upper()
    env_prefix = f"[{env}] " if env else ""
    label = (
        f"{state_emoji(inst.get('state'))} {env_prefix}{platform_icon(inst)} "
        f"{inst.get('name', 'N/A')} ({inst.get('id', '?')}) - {inst.get('ip', 'N/A')}"
    )
    if show_profile and inst.get("profile"):
        label = f"[{inst['profile']}] {label}"
    return label


def instance_table(
    instances: list[dict[str, Any]],
    show_account: bool = False,
    ssm_status: dict[str, str] | None = None,
    max_rows: int | None = None,
) -> Table:
    """Build a Rich Table for a list of instance dicts, adapting columns to terminal width."""
    cols = shutil.get_terminal_size().columns
    if ssm_status is None and any("ssm_ping" in i for i in instances):
        ssm_status = {i["id"]: i.get("ssm_ping", "Unknown") for i in instances}

    show_profile_region = show_account and cols >= 95
    show_ip = cols >= 75
    show_type = cols >= 105
    show_env = cols >= 115
    show_started = cols >= 125
    show_ssm = (ssm_status is not None) and cols >= 130
    show_agent = any(i.get("agent_version") for i in instances) and cols >= 165
    show_az_name = cols >= 140
    show_az_id = cols >= 150

    table = Table(show_lines=False, pad_edge=True, box=None)

    if show_profile_region:
        table.add_column("Profile", style="magenta")
        table.add_column("Region", style="cyan")

    table.add_column("OS", style="dim", width=2)
    table.add_column("Name", style="green")
    table.add_column("Instance ID", style="yellow")

    if show_ip:
        table.add_column("Private IP", style="white")
    if show_type:
        table.add_column("Type", style="dim")

    table.add_column("State")

    if show_started:
        table.add_column("Started", style="dim")
    if show_ssm:
        table.add_column("SSM", style="dim")
    if show_agent:
        table.add_column("SSM Agent", style="dim")
    if show_env:
        table.add_column("Env", style="blue")
    if show_az_name:
        table.add_column("AZ Name", style="dim")
    if show_az_id:
        table.add_column("AZ ID", style="dim")

    sorted_list = sort_instances(instances)
    if max_rows is not None and max_rows > 0:
        sorted_list = sorted_list[:max_rows]

    for inst in sorted_list:
        row: list[Any] = []
        if show_profile_region:
            row += [
                Text(str(inst.get("profile") or "")),
                Text(str(inst.get("region") or "")),
            ]

        row += [
            platform_icon(inst),
            Text(str(inst.get("name") or "N/A")),
            Text(str(inst.get("id") or "")),
        ]

        if show_ip:
            row.append(Text(str(inst.get("ip") or "N/A")))
        if show_type:
            row.append(Text(str(inst.get("instance_type") or "")))

        row.append(state_styled(inst.get("state")))

        if show_started:
            row.append(format_relative_time(inst.get("launch_time")))
        if show_ssm and ssm_status is not None:
            status = ssm_status.get(inst["id"], "Unknown")
            if status == "Online":
                row.append(Text("●", style="green"))
            elif status == "Offline":
                row.append(Text("●", style="red"))
            else:
                row.append(Text("○", style="dim"))
        if show_agent:
            row.append(Text(str(inst.get("agent_version") or "")))
        if show_env:
            row.append(Text(get_env_tag(inst)))
        if show_az_name:
            row.append(Text(str(inst.get("az_name") or "")))
        if show_az_id:
            row.append(Text(str(inst.get("az_id") or "")))

        table.add_row(*row)

    return table


def display_instance_tags(instance: dict[str, Any], tags: dict[str, Any]) -> None:
    """Render an instance's tags as a Rich panel with a key=value table."""
    tag_table = Table(show_header=True, box=None, pad_edge=True)
    tag_table.add_column("Key", style="cyan bold", min_width=20)
    tag_table.add_column("Value", style="white")
    for key in sorted(tags.keys()):
        tag_table.add_row(Text(str(key)), Text(str(tags[key])))
    title = f"{escape(str(instance.get('name', 'N/A')))}  [dim]({escape(str(instance.get('id', '')))})[/]"
    console.print(Panel(tag_table, title=title, border_style="blue", padding=(0, 1)))


def export_instances_csv(instances: list[dict[str, Any]], show_account: bool = False) -> str:
    """Export instances to a CSV string."""
    output = io.StringIO()
    writer = csv.writer(output)
    headers: list[str] = []
    if show_account:
        headers += ["Profile", "Region"]
    headers += [
        "OS",
        "Name",
        "Instance ID",
        "Private IP",
        "Type",
        "State",
        "SSM Agent",
        "Started",
        "Env",
        "AZ Name",
        "AZ ID",
    ]
    writer.writerow(headers)
    for inst in instances:
        row: list[Any] = []
        if show_account:
            row += [inst.get("profile", ""), inst.get("region", "")]
        row += [
            detect_platform(inst),
            inst.get("name", ""),
            inst.get("id", ""),
            inst.get("ip", "N/A"),
            inst.get("instance_type", ""),
            inst.get("state", ""),
            inst.get("agent_version", ""),
            inst.get("launch_time", ""),
            get_env_tag(inst),
            inst.get("az_name", ""),
            inst.get("az_id", ""),
        ]
        writer.writerow(row)
    return output.getvalue()


def copy_to_clipboard(text: str) -> bool:
    """Copy text to the system clipboard (best-effort)."""
    system = platform.system()
    try:
        if system == "Darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
        elif system == "Linux":
            if shutil.which("wl-copy"):
                subprocess.run(["wl-copy"], input=text.encode("utf-8"), check=True)
            elif shutil.which("xclip"):
                subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), check=True)
            elif shutil.which("xsel"):
                subprocess.run(["xsel", "--clipboard", "--input"], input=text.encode("utf-8"), check=True)
            else:
                return False
        elif system == "Windows":
            subprocess.run(["clip"], input=text.encode("utf-8"), check=True)
        else:
            return False
        return True
    except Exception:
        return False


def check_ssm_plugin(plugin_url: str | None = None) -> None:
    if shutil.which("session-manager-plugin") is None:
        url = plugin_url or DEFAULT_SSM_PLUGIN_URL
        console.print("\n[red]✗ 'session-manager-plugin' is not installed or not in your PATH.[/]")
        console.print(f"  Install from: {url}")
        sys.exit(1)


def check_aws_cli_version() -> None:
    """Verify AWS CLI v2 is installed (advisory warning if missing — direct boto3 still works)."""
    from ssmbox.aws import find_aws_cli_v2

    if find_aws_cli_v2() is None:
        console.print(
            "[yellow]⚠ AWS CLI v2 not detected on PATH. Core SSM sessions still work via boto3 + "
            "session-manager-plugin, but automatic `aws sso login` requires AWS CLI v2.[/]"
        )


# ── Search & filter parsing ───────────────────────────────────────────────────


def parse_terms(search_string: str | None) -> list[str]:
    """Split a comma-separated search string into deduplicated, trimmed terms."""
    terms: list[str] = []
    seen: set[str] = set()
    for raw in (search_string or "").split(","):
        term = raw.strip()
        if term and term.lower() not in seen:
            seen.add(term.lower())
            terms.append(term)
    return terms


def parse_tag_filters(raw_tags: Any) -> list[tuple[str, str | None]]:
    """Parse repeatable ``--tag`` specs into ``[(key, value_or_None), ...]``.

    - ``env=prod`` -> ``('env', 'prod')`` (exact case-sensitive value match)
    - ``env``      -> ``('env', None)``   (matches any instance having tag key ``env``)
    """
    if not raw_tags:
        return []
    parsed: list[tuple[str, str | None]] = []
    for item in raw_tags:
        if isinstance(item, tuple) and len(item) == 2:
            key, val = item
        else:
            text = str(item or "").strip()
            if not text:
                raise ValueError("tag filter must not be empty")
            if "=" in text:
                key, val = text.split("=", 1)
                key = key.strip()
            else:
                key, val = text, None
        if not key:
            raise ValueError(f"invalid tag filter {item!r}: key must not be empty")
        parsed.append((key, val))
    return parsed


def parse_platform_filter(raw_platform: str | None) -> str | None:
    """Normalize a platform filter (``linux``|``windows``) to ``'Linux'``|``'Windows'``|``None``."""
    if raw_platform is None:
        return None
    text = str(raw_platform).strip().lower()
    if not text:
        return None
    if text in ("linux", "unix"):
        return "Linux"
    if text in ("windows", "win"):
        return "Windows"
    raise ValueError(f"invalid platform {raw_platform!r}: expected 'linux' or 'windows'")


def extract_inline_filters(search_string: str | None) -> tuple[list[str], list[str], str | None]:
    """Split comma-separated search tokens into ``(plain_terms, tag_specs, platform)``.

    Tokens like ``tag:Env=prod``, ``tag:Owner``, ``os:linux``, or ``platform:windows``
    become structured AND filters; all other tokens stay plain OR search terms.
    """
    plain: list[str] = []
    tags: list[str] = []
    platform_val: str | None = None
    for token in parse_terms(search_string):
        low = token.lower()
        if low.startswith("tag:") and len(token) > 4:
            tags.append(token[4:].strip())
        elif low.startswith("os:") and len(token) > 3:
            platform_val = parse_platform_filter(token[3:])
        elif low.startswith("platform:") and len(token) > 9:
            platform_val = parse_platform_filter(token[9:])
        else:
            plain.append(token)
    return plain, tags, platform_val


def instance_matches_filters(
    inst: dict[str, Any],
    tag_filters: Any = None,
    platform_filter: str | None = None,
) -> bool:
    """True if ``inst`` satisfies all ANDed tag filters and the optional platform filter."""
    if platform_filter:
        norm_plat = parse_platform_filter(platform_filter)
        if norm_plat and detect_platform(inst).lower() != norm_plat.lower():
            return False
    if tag_filters:
        parsed_tags = parse_tag_filters(tag_filters)
        tags = inst.get("tags") or {}
        if not isinstance(tags, dict):
            return False
        for key, val in parsed_tags:
            if key not in tags:
                return False
            if val is not None and str(tags[key]) != val:
                return False
    return True


def _term_matches(inst: dict[str, Any], term: str) -> bool:
    q = term.lower()
    if q in str(inst.get("name") or "").lower():
        return True
    if q in str(inst.get("id") or "").lower():
        return True
    if q in str(inst.get("ip") or "").lower():
        return True
    tags = inst.get("tags") or {}
    if isinstance(tags, dict):
        for val in tags.values():
            if val is not None and q in str(val).lower():
                return True
    return False


def instance_matches(
    inst: dict[str, Any],
    search_string: str | None,
    tag_filters: Any = None,
    platform_filter: str | None = None,
) -> bool:
    """True if ``inst`` matches any comma-separated plain term AND all structured filters."""
    plain_terms, inline_tags, inline_platform = extract_inline_filters(search_string)
    merged_tags = list(tag_filters or []) + inline_tags
    merged_platform = platform_filter or inline_platform
    if not instance_matches_filters(inst, tag_filters=merged_tags, platform_filter=merged_platform):
        return False
    if not plain_terms:
        return True
    return any(_term_matches(inst, t) for t in plain_terms)


def display_instance_card(inst: dict[str, Any]) -> None:
    """Render a detail panel for a single instance before connecting."""
    env = get_env_tag(inst).lower()
    if env in ("prod", "production"):
        border_style = "bold red"
        title = "[bold red]🚨 PRODUCTION SERVER PROFILE 🚨[/]"
    elif env in ("staging", "stage", "stg"):
        border_style = "bold yellow"
        title = "[bold yellow]⚡ STAGING SERVER PROFILE ⚡[/]"
    else:
        border_style = "bold green"
        title = "[bold green]☘  SERVER PROFILE ☘[/]"

    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column("Key", style="cyan", width=15)
    table.add_column("Value", style="white")

    os_name = str(inst.get("platform") or detect_platform(inst) or "Unknown")
    state = str(inst.get("state") or "unknown")
    state_style = "green" if state == "running" else "red" if state in ("stopped", "terminated") else "yellow"

    table.add_row("Name", Text(str(inst.get("name") or "N/A"), style="bold white"))
    table.add_row("Instance ID", Text(str(inst.get("id") or "N/A")))
    table.add_row("Private IP", Text(str(inst.get("ip") or "N/A")))
    table.add_row("Instance Type", Text(str(inst.get("instance_type") or "N/A")))
    table.add_row("OS", Text(os_name))
    if inst.get("agent_version"):
        table.add_row("SSM Agent", Text(str(inst["agent_version"])))
    table.add_row("State", Text(state, style=state_style))
    table.add_row("Profile (AWS)", Text(str(inst.get("profile") or "N/A"), style="magenta"))
    region_str = str(inst.get("region") or "N/A")
    az_str = f"{inst.get('az_name', 'N/A')} ({inst.get('az_id', 'N/A')})"
    table.add_row("Region & AZ", f"[cyan]{escape(region_str)}[/] / {escape(az_str)}")

    launch_time = inst.get("launch_time")
    if launch_time:
        rel = format_relative_time(str(launch_time))
        table.add_row("Launch Time", Text(f"{launch_time} ({rel})" if rel else str(launch_time)))

    tags = inst.get("tags") or {}
    if isinstance(tags, dict) and tags:
        tag_parts = [
            f"[bold cyan]{escape(str(k))}[/]={escape(str(v))}"
            for k, v in sorted(tags.items())
            if k != "Name"
        ]
        if tag_parts:
            table.add_row("Tags", ", ".join(tag_parts))

    console.print()
    console.print(Panel(table, title=title, border_style=border_style, padding=(1, 2)))


def display_security_groups(sg_details: list[dict[str, Any]]) -> None:
    """Print resolved security group ingress & egress rules."""
    if not sg_details:
        console.print("[yellow]⚠ No security group details found or failed to retrieve.[/]")
        return

    for sg in sg_details:
        ingress_table = Table(title="Ingress Rules (Inbound)", show_header=True, box=None, expand=True)
        ingress_table.add_column("Protocol", style="cyan", width=8)
        ingress_table.add_column("Port Range", style="green", width=12)
        ingress_table.add_column("Source", style="yellow", width=25)
        ingress_table.add_column("Resolved Info / Description", style="white")

        for rule in sg["ingress"]:
            desc = rule["description"]
            resolved = rule["resolved"]
            info = resolved
            if desc:
                escaped_desc = escape(str(desc))
                info = f"{info}\n[dim]Desc:[/] {escaped_desc}" if info else escaped_desc
            ingress_table.add_row(
                str(rule["proto"]).upper(),
                str(rule["ports"]),
                Text(str(rule["source_dest"])),
                info or "-",
            )

        egress_table = Table(title="Egress Rules (Outbound)", show_header=True, box=None, expand=True)
        egress_table.add_column("Protocol", style="cyan", width=8)
        egress_table.add_column("Port Range", style="green", width=12)
        egress_table.add_column("Destination", style="yellow", width=25)
        egress_table.add_column("Resolved Info / Description", style="white")

        for rule in sg["egress"]:
            desc = rule["description"]
            resolved = rule["resolved"]
            info = resolved
            if desc:
                escaped_desc = escape(str(desc))
                info = f"{info}\n[dim]Desc:[/] {escaped_desc}" if info else escaped_desc
            egress_table.add_row(
                str(rule["proto"]).upper(),
                str(rule["ports"]),
                Text(str(rule["source_dest"])),
                info or "-",
            )

        sg_title = (
            f"[bold green]🛡️ Security Group:[/] "
            f"[bold white]{escape(str(sg['name']))} ({escape(str(sg['id']))})[/]"
        )
        vpc_info = (
            f"[dim]VPC:[/] {escape(str(sg['vpc_id']))} | "
            f"[dim]Description:[/] {escape(str(sg['description']))}"
        )

        content = Table.grid(padding=1)
        content.add_row(Text.from_markup(vpc_info))
        content.add_row(ingress_table)
        content.add_row(egress_table)

        console.print(Panel(content, title=sg_title, border_style="blue", padding=(1, 2)))
        console.print()
