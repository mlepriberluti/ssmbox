"""Connection dispatcher and interactive remote command / file-transfer menus."""

from __future__ import annotations

from typing import Any

import questionary

from ssmbox.aws import create_session
from ssmbox.commands import (
    DEFAULT_COMMAND_TIMEOUT,
    CommandResult,
    execute_command_batch,
    execute_command_single,
    print_command_panel,
)
from ssmbox.config import log_connection
from ssmbox.constants import GO_BACK, console
from ssmbox.helpers import detect_platform, prompt_go_back
from ssmbox.port_forward import (
    forward_port,
    is_local_port_in_use,
    parse_remote_forward_spec,
    port_forward,
    remote_host_forward,
)
from ssmbox.rdp import quick_rdp
from ssmbox.shell import (
    connect_to_instance,
    ignore_session_signals,
    start_ssm_session_cmd,
    terminate_ssm_session,
)
from ssmbox.ssh_tunnel import download_file_ssh, quick_sftp, ssh_file_transfer, upload_file_ssh
from ssmbox.transfer_ui import (
    download_archive_s3_interactive,
    inband_download_interactive,
    inband_upload_interactive,
    upload_file_interactive,
)

__all__ = [
    "batch_remote_command",
    "connect_to_instance",
    "dispatch_connection",
    "download_file_ssh",
    "file_transfer",
    "forward_port",
    "ignore_session_signals",
    "is_local_port_in_use",
    "parse_remote_forward_spec",
    "port_forward",
    "quick_rdp",
    "quick_sftp",
    "remote_host_forward",
    "run_remote_command",
    "ssh_file_transfer",
    "start_ssm_session_cmd",
    "terminate_ssm_session",
    "upload_file_ssh",
]


def run_remote_command(
    profile: str,
    region: str,
    instance: dict[str, Any],
    command: str | None = None,
    timeout: int = DEFAULT_COMMAND_TIMEOUT,
) -> CommandResult | None:
    """Run a one-shot command on a remote instance via SSM Run Command."""
    if command is None:
        command = questionary.text("Command to run on remote instance:").ask()
    if not command:
        return None

    console.print(f"\n[cyan]→ Running command on {instance['name']}…[/]")
    log_connection(profile, region, instance, f"remote_cmd:{command[:50]}")

    try:
        session = create_session(profile_name=profile, region_name=region)
        with console.status(f"[cyan]Running on {instance['name']} (timeout {int(timeout)}s)…[/]"):
            res = execute_command_single(
                session,
                region,
                instance,
                command,
                profile=profile,
                timeout=timeout,
            )
        if res.command_id:
            console.print(f"[dim]Command ID: {res.command_id}[/]")
        print_command_panel(res)
        return res
    except Exception as exc:
        console.print(f"[red]✗ Failed to run command: {exc}[/]")
        return None


def batch_remote_command(
    config: dict[str, Any],
    instances: list[dict[str, Any]],
    command: str,
    timeout: int = DEFAULT_COMMAND_TIMEOUT,
    concurrency: int = 0,
) -> list[CommandResult]:
    """Run ``command`` across many instances in parallel, skipping offline SSM agents."""
    console.print(f"\n[cyan]→ Running command on {len(instances)} instance(s)…[/]")

    def _on_skipped(inst: dict[str, Any], ping: str) -> None:
        console.print(
            f"[yellow]⚠ Skipping {inst.get('name', inst['id'])} ({inst['id']}): "
            f"SSM status is '{ping}' (not Online).[/]"
        )

    results, _ = execute_command_batch(
        config,
        instances,
        command,
        timeout=timeout,
        concurrency=concurrency,
        skip_offline=True,
        on_done=print_command_panel,
        on_skipped=_on_skipped,
    )
    return results


def file_transfer(
    config: dict[str, Any],
    profile: str,
    region: str,
    instance: dict[str, Any],
) -> None:
    """Interactive file-transfer method picker (SSM SSH, in-band SSM, or S3)."""
    is_linux = detect_platform(instance or {}) != "Windows"
    choices = []
    if is_linux:
        choices.extend([
            questionary.Choice("⚡ Upload file/folder via SSM SSH (direct, no S3/SFTP)", value="ssh_upload"),
            questionary.Choice("⚡ Download file/folder via SSM SSH (direct, no S3/SFTP)", value="ssh_download"),
        ])
    choices.extend([
        questionary.Choice("📦 Quick upload small file in-band via SSM (no S3/SSH, ≤2 MB)", value="inband_upload"),
        questionary.Choice("📦 Quick download small file in-band via SSM (no S3/SSH, ≤18 KB)", value="inband_download"),
        questionary.Choice("☁  Upload file via S3 (local → S3 → instance)", value="upload"),
        questionary.Choice("☁  Download path as zip archive via S3 (instance → S3 → local)", value="download"),
    ])
    direction = prompt_go_back(choices, "Transfer method & direction:")
    if direction is None or direction == GO_BACK:
        return
    if direction == "ssh_upload":
        upload_file_ssh(config, profile, region, instance)
    elif direction == "ssh_download":
        download_file_ssh(config, profile, region, instance)
    elif direction == "inband_upload":
        inband_upload_interactive(profile, region, instance)
    elif direction == "inband_download":
        inband_download_interactive(profile, region, instance)
    elif direction == "upload":
        upload_file_interactive(config, profile, region, instance)
    else:
        download_archive_s3_interactive(config, profile, region, instance)


def dispatch_connection(
    mode: str,
    profile: str,
    region: str,
    instance: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> None:
    """Dispatch to the right connection handler based on ``mode``."""
    cfg = config or {}
    if mode == "grid":
        from ssmbox.grid import flow_grid

        flow_grid(cfg, seed=[{**instance, "profile": profile, "region": region}])
    elif mode == "port_forward":
        port_forward(profile, region, instance)
    elif mode == "remote_host_forward":
        remote_host_forward(profile, region, instance)
    elif mode == "remote_cmd":
        run_remote_command(profile, region, instance)
    elif mode == "file_transfer":
        file_transfer(cfg, profile, region, instance)
    elif mode == "ssh_file_transfer":
        ssh_file_transfer(cfg, profile, region, instance)
    elif mode == "quick_rdp":
        quick_rdp(profile, region, instance, cfg)
    elif mode == "quick_sftp":
        quick_sftp(profile, region, instance, config=cfg)
    else:
        connect_to_instance(profile, region, instance, config=cfg)
