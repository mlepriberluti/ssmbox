"""SSM port forwarding and remote-host tunneling (including saved presets)."""

from __future__ import annotations

import platform
import socket
import subprocess
import time
from typing import Any

import questionary

from ssmbox.config import (
    add_port_preset,
    load_port_presets,
    log_connection,
    save_history,
)
from ssmbox.constants import GO_BACK, console
from ssmbox.helpers import platform_icon, prompt_go_back
from ssmbox.shell import ignore_session_signals, start_ssm_session_cmd, terminate_ssm_session


def parse_remote_forward_spec(spec: str | None) -> tuple[str, int]:
    """Parse a remote port-forward spec: ``'5432'`` -> ``('', 5432)``,
    ``'rds.internal:5432'`` -> ``('rds.internal', 5432)``.
    """
    text = (spec or "").strip()
    if not text:
        raise ValueError("remote target must not be empty")
    if ":" in text:
        host, port_str = text.rsplit(":", 1)
        if not host:
            raise ValueError(f"remote {spec!r}: host must not be empty when using host:port form")
        if ":" in host:
            raise ValueError(f"remote {spec!r}: IPv6 addresses are not supported (use hostnames or IPv4)")
    else:
        host, port_str = "", text
    try:
        port = int(port_str)
    except ValueError as exc:
        raise ValueError(f"invalid port {port_str!r}: must be an integer") from exc
    if not (1 <= port <= 65535):
        raise ValueError(f"invalid port {port}: must be between 1 and 65535")
    return host, port


def is_local_port_in_use(port: int) -> tuple[bool, str]:
    """Check whether ``127.0.0.1:<port>`` is already bound and inspect owning PIDs on POSIX."""
    system = platform.system()
    in_use = False
    details = ""

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", port))
    except OSError:
        in_use = True

    if in_use and system in ("Darwin", "Linux"):
        try:
            out = subprocess.check_output(["lsof", "-t", f"-i:{port}"], text=True).strip()
            processes = []
            for pid in out.split("\n"):
                if not pid:
                    continue
                cmd_out = subprocess.check_output(["ps", "-p", pid, "-o", "comm="], text=True).strip()
                processes.append(f"{cmd_out} (PID: {pid})")
            if processes:
                details = f"Used by: {', '.join(processes)}"
        except Exception:
            pass
    return in_use, details


def _check_local_port(port: int) -> bool:
    in_use, details = is_local_port_in_use(port)
    if in_use:
        console.print(f"[yellow]⚠ Warning: Local port {port} appears to be in use.[/]")
        if details:
            console.print(f"  [dim]{details}[/]")
        if not questionary.confirm("Do you want to attempt forwarding anyway?", default=True).ask():
            return False
    return True


def forward_port(
    profile: str,
    region: str,
    instance: dict[str, Any],
    local_port: int,
    remote_port: int,
    remote_host: str | None = None,
    check_port: bool = True,
) -> bool:
    """Start an SSM port-forwarding tunnel (local port or remote host:port)."""
    l_port = int(local_port)
    r_port = int(remote_port)
    if not (1 <= l_port <= 65535) or not (1 <= r_port <= 65535):
        console.print("[red]✗ Ports must be between 1 and 65535.[/]")
        return False

    if check_port and not _check_local_port(l_port):
        return False

    plat = platform_icon(instance)
    if remote_host:
        doc_name = "AWS-StartPortForwardingSessionToRemoteHost"
        params = {
            "host": [remote_host],
            "portNumber": [str(r_port)],
            "localPortNumber": [str(l_port)],
        }
        mode_tag = f"remote_host_forward:{l_port}->{remote_host}:{r_port}"
        console.print(
            f"\n[cyan]🔌 Starting remote host forwarding: localhost:{l_port} → "
            f"{plat} {instance['name']} → {remote_host}:{r_port}…[/]"
        )
        stop_label = "Remote host forwarding stopped."
    else:
        doc_name = "AWS-StartPortForwardingSession"
        params = {"portNumber": [str(r_port)], "localPortNumber": [str(l_port)]}
        mode_tag = f"port_forward:{l_port}->{r_port}"
        console.print(
            f"\n[cyan]🔌 Starting port forwarding tunnel: localhost:{l_port} → "
            f"{plat} {instance['name']}:{r_port}…[/]"
        )
        stop_label = "Port forwarding stopped."

    try:
        cmd, session_id, ssm_client = start_ssm_session_cmd(
            profile,
            region,
            instance["id"],
            document_name=doc_name,
            parameters=params,
        )
    except Exception as exc:
        console.print(f"[red]✗ Failed to start port forwarding session: {exc}[/]")
        return False

    log_connection(profile, region, instance, mode_tag)
    save_history(profile, region, instance)

    start_time = time.time()
    try:
        with ignore_session_signals():
            subprocess.run(cmd)
    except KeyboardInterrupt:
        pass
    finally:
        terminate_ssm_session(ssm_client, session_id)
    duration = time.time() - start_time

    log_connection(profile, region, instance, mode_tag, duration_seconds=duration)
    console.print(f"\n[dim]{stop_label} Duration: {int(duration)}s[/]")
    return True


def port_forward(profile: str, region: str, instance: dict[str, Any]) -> None:
    """Interactively set up a local port-forwarding tunnel to ``instance``."""
    local_port = questionary.text("Local port to bind:", default="8080").ask()
    if not local_port:
        return
    remote_port = questionary.text("Remote port on instance:", default="80").ask()
    if not remote_port:
        return

    try:
        l_port = int(local_port)
        r_port = int(remote_port)
    except ValueError:
        console.print("[red]✗ Ports must be integers.[/]")
        return

    forward_port(profile, region, instance, l_port, r_port)


def remote_host_forward(
    profile: str,
    region: str,
    instance: dict[str, Any],
    local_port: int | None = None,
    remote_port: int | None = None,
    remote_host: str | None = None,
) -> None:
    """Forward a local port through ``instance`` to a private remote host (e.g. RDS)."""
    if not (local_port and remote_port and remote_host):
        presets = load_port_presets()
        choices = []
        for preset in presets:
            host_label = f" ({preset['remote_host']})" if preset.get("remote_host") else ""
            choices.append(
                questionary.Choice(
                    f"{preset['name']} [local:{preset['local_port']} → remote:{preset['remote_port']}{host_label}]",
                    value=preset,
                )
            )
        choices.append(questionary.Choice("✏  Enter settings manually", value="__MANUAL__"))

        picked = prompt_go_back(choices, "Select a preset or manual config:")
        if picked is None or picked == GO_BACK:
            return

        if picked == "__MANUAL__":
            lp_text = questionary.text("Local port to bind:", default="3306").ask()
            if not lp_text:
                return
            remote_host = questionary.text("Remote endpoint (e.g., RDS endpoint):").ask()
            if not remote_host:
                return
            rp_text = questionary.text("Remote host port:", default="3306").ask()
            if not rp_text:
                return

            try:
                l_port = int(lp_text)
                r_port = int(rp_text)
            except ValueError:
                console.print("[red]✗ Ports must be integers.[/]")
                return

            if questionary.confirm("Save this config as a preset?", default=True).ask():
                preset_name = questionary.text("Preset name (e.g., prod-db-mysql):").ask()
                if preset_name:
                    add_port_preset(preset_name, l_port, r_port, remote_host)
        else:
            l_port = int(picked["local_port"])
            r_port = int(picked["remote_port"])
            remote_host = picked.get("remote_host") or None
    else:
        l_port = int(local_port)
        r_port = int(remote_port)

    forward_port(profile, region, instance, l_port, r_port, remote_host=remote_host)
