"""Quick RDP workflow for Windows EC2 instances over SSM port forwarding.

Creates a unique temporary local administrator account via SSM, forwards RDP
(3389), launches the local RDP client, and guarantees cleanup of the tunnel,
temporary ``0600`` ``.rdp`` file, and remote Windows user on exit.
"""

from __future__ import annotations

import os
import platform
import secrets
import socket
import string
import subprocess
import tempfile
import threading
import time
import uuid
from typing import Any

from rich.panel import Panel

from ssmbox.aws import create_session, make_client
from ssmbox.config import log_connection, save_history
from ssmbox.constants import console
from ssmbox.helpers import copy_to_clipboard, platform_icon
from ssmbox.port_forward import is_local_port_in_use
from ssmbox.shell import start_ssm_session_cmd, terminate_ssm_session


def run_ssm_powershell(
    session: Any,
    region: str,
    instance_id: str,
    script: str,
    timeout: int = 30,
) -> tuple[bool, str, str]:
    """Run a PowerShell script on a Windows instance via SSM. Returns ``(ok, stdout, stderr)``."""
    try:
        ssm_client = make_client(session, "ssm", region_name=region)
        resp = ssm_client.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunPowerShellScript",
            Parameters={"commands": [script]},
            TimeoutSeconds=timeout,
        )
        command_id = resp["Command"]["CommandId"]

        result = None
        not_found = getattr(getattr(ssm_client, "exceptions", None), "InvocationDoesNotExist", None)
        for _ in range(timeout):
            time.sleep(2)
            try:
                result = ssm_client.get_command_invocation(
                    CommandId=command_id,
                    InstanceId=instance_id,
                )
                if result["Status"] in ("Success", "Failed", "Cancelled", "TimedOut"):
                    break
            except Exception as exc:
                if not_found is not None and isinstance(exc, not_found):
                    continue
                if type(exc).__name__ == "InvocationDoesNotExist":
                    continue
                raise

        if result is None:
            return False, "", "Timed out waiting for command result"
        stdout = result.get("StandardOutputContent", "")
        stderr = result.get("StandardErrorContent", "")
        return result["Status"] == "Success", stdout, stderr
    except Exception as exc:
        return False, "", str(exc)


def generate_rdp_username() -> str:
    """Generate a unique Windows-safe temporary local username (<= 20 chars)."""
    return f"ssmbox-rdp-{uuid.uuid4().hex[:6]}"


def generate_rdp_password(length: int = 16) -> str:
    """Generate a random strong password with upper, lower, digits, and symbols."""
    symbols = "!@#$%&*"
    alphabet = string.ascii_letters + string.digits + symbols
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(c in string.ascii_lowercase for c in password)
            and any(c in string.ascii_uppercase for c in password)
            and any(c in string.digits for c in password)
            and any(c in symbols for c in password)
        ):
            return password


def create_rdp_user(
    session: Any,
    region: str,
    instance_id: str,
    username: str,
    password: str,
) -> tuple[bool, str, str]:
    """Create a temporary local Windows user and add it to Administrators via SSM."""
    ps_script = f"""
$ErrorActionPreference = 'Stop'
$Password = ConvertTo-SecureString '{password}' -AsPlainText -Force
try {{
    $existing = Get-LocalUser -Name '{username}' -ErrorAction SilentlyContinue
    if ($existing) {{
        Remove-LocalUser -Name '{username}'
        Write-Output 'Removed existing user'
    }}
}} catch {{}}
New-LocalUser -Name '{username}' -Password $Password -FullName 'SSM Quick RDP' -Description 'Temporary RDP user created by ssmbox' -PasswordNeverExpires
Add-LocalGroupMember -Group 'Administrators' -Member '{username}'
Write-Output 'SSM_RDP_USER_CREATED'
"""
    return run_ssm_powershell(session, region, instance_id, ps_script, timeout=30)


def remove_rdp_user(
    session: Any,
    region: str,
    instance_id: str,
    username: str,
) -> tuple[bool, str, str]:
    """Remove a temporary local Windows user via SSM."""
    ps_script = f"""
$ErrorActionPreference = 'SilentlyContinue'
Remove-LocalUser -Name '{username}' -ErrorAction SilentlyContinue
Write-Output 'SSM_RDP_USER_REMOVED'
"""
    return run_ssm_powershell(session, region, instance_id, ps_script, timeout=30)


def find_available_rdp_port(preferred: int = 3389) -> int:
    """Find an available local port, starting with ``preferred``."""
    for candidate in (preferred, 13389, 23389, 33389, 43389):
        in_use, _ = is_local_port_in_use(candidate)
        if not in_use:
            return candidate
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def write_private_rdp_file(instance_id: str, local_port: int, username: str) -> str | None:
    """Write a temporary ``.rdp`` file with ``0600`` permissions."""
    rdp_content = (
        f"full address:s:localhost:{local_port}\n"
        f"username:s:{username}\n"
        "prompt for credentials:i:1\n"
        "administrative session:i:1\n"
    )
    path = os.path.join(
        tempfile.gettempdir(),
        f"ssmbox_rdp_{instance_id}_{uuid.uuid4().hex[:8]}.rdp",
    )
    try:
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            if os.name != "nt":
                os.chmod(path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(rdp_content)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        return path
    except Exception as exc:
        console.print(f"[yellow]⚠ Could not create .rdp file: {exc}[/]")
        return None


def _auto_fill_rdp_password(app_name: str, password: str) -> None:
    time.sleep(3.5)
    escaped_pw = password.replace("\\", "\\\\").replace('"', '\\"')
    script = f'''
    tell application "System Events"
        if exists process "{app_name}" then
            set frontmost of process "{app_name}" to true
            delay 0.8
            keystroke "{escaped_pw}"
            delay 0.2
            key code 36
        end if
    end tell
    '''
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True)
    except Exception:
        pass


def quick_rdp(
    profile: str,
    region: str,
    instance: dict[str, Any],
    _config: dict[str, Any] | None = None,
) -> None:
    """Full Quick RDP workflow: create temp user, forward 3389, open RDP client, clean up."""
    plat = platform_icon(instance)
    console.print(f"\n[cyan]🖥  Quick RDP to {plat} {instance['name']} ({instance['id']})[/]")

    username = generate_rdp_username()
    password = generate_rdp_password()
    session = create_session(profile_name=profile, region_name=region)

    console.print(f"\n[cyan]→ Creating temporary user '{username}' on {instance['name']}…[/]")
    with console.status("[cyan]Running PowerShell via SSM…[/]"):
        success, stdout, stderr = create_rdp_user(session, region, instance["id"], username, password)
    if not success or "SSM_RDP_USER_CREATED" not in stdout:
        console.print("[red]✗ Failed to create RDP user.[/]")
        if stderr:
            console.print(Panel(stderr, title="[red]stderr[/]", border_style="red"))
        if stdout:
            console.print(Panel(stdout, title="stdout", border_style="dim"))
        return
    console.print("[green]✓ User created and added to Administrators.[/]")

    pf_process: subprocess.Popen[Any] | None = None
    pf_session_id: str | None = None
    pf_ssm_client: Any = None
    rdp_file: str | None = None
    start_time: float | None = None

    try:
        local_port = find_available_rdp_port(3389)
        if local_port != 3389:
            console.print(f"[yellow]⚠ Port 3389 is in use. Using port {local_port} instead.[/]")

        console.print(f"[cyan]→ Starting port forwarding localhost:{local_port} → {instance['name']}:3389…[/]")
        try:
            pf_cmd, pf_session_id, pf_ssm_client = start_ssm_session_cmd(
                profile,
                region,
                instance["id"],
                document_name="AWS-StartPortForwardingSession",
                parameters={"portNumber": ["3389"], "localPortNumber": [str(local_port)]},
                session=session,
            )
        except Exception as exc:
            console.print(f"[red]✗ Failed to start RDP port forwarding: {exc}[/]")
            return

        pf_process = subprocess.Popen(pf_cmd)
        time.sleep(3)
        if pf_process.poll() is not None:
            console.print("[red]✗ Port forwarding process exited unexpectedly.[/]")
            return

        console.print("[green]✓ Port forwarding active.[/]")

        if copy_to_clipboard(password):
            console.print("[green]📋 Password copied to clipboard — paste it when prompted.[/]")
        else:
            console.print(f"[yellow]📋 Password (copy manually): {password}[/]")

        console.print(f"[dim]   Username: {username}[/]")
        console.print(f"[dim]   Address:  localhost:{local_port}[/]")

        rdp_file = write_private_rdp_file(instance["id"], local_port, username)

        rdp_opened = False
        if platform.system() == "Darwin" and rdp_file:
            for app in ("Windows App", "Microsoft Remote Desktop"):
                if os.path.exists(f"/Applications/{app}.app"):
                    try:
                        subprocess.Popen(["open", "-a", app, rdp_file])
                        console.print(f"[green]→ Opened {app}.[/]")
                        rdp_opened = True
                        threading.Thread(
                            target=_auto_fill_rdp_password,
                            args=(app, password),
                            daemon=True,
                        ).start()
                        console.print(
                            "[dim]   (Auto-filling password — ensure your terminal has Accessibility permissions)[/]"
                        )
                        break
                    except Exception:
                        continue
            if not rdp_opened:
                try:
                    subprocess.Popen(["open", rdp_file])
                    console.print("[green]→ Opened default RDP client.[/]")
                    rdp_opened = True
                except Exception:
                    pass
        elif rdp_file and platform.system() == "Windows":
            try:
                os.startfile(rdp_file)  # type: ignore[attr-defined]
                console.print("[green]→ Opened Remote Desktop Connection.[/]")
                rdp_opened = True
            except Exception:
                pass
        elif rdp_file:
            try:
                subprocess.Popen(["xdg-open", rdp_file])
                console.print("[green]→ Opened default RDP client.[/]")
                rdp_opened = True
            except Exception:
                pass

        if not rdp_opened:
            console.print(
                f"[yellow]⚠ Could not auto-open RDP client. Connect manually to localhost:{local_port}[/]"
            )

        console.print("\n[bold cyan]Press Ctrl+C when done to close the session and remove the temporary user.[/]")
        save_history(profile, region, instance)
        start_time = time.time()

        try:
            pf_process.wait()
        except KeyboardInterrupt:
            console.print("\n[cyan]Ctrl+C received. Cleaning up…[/]")
    finally:
        if pf_process is not None and pf_process.poll() is None:
            pf_process.terminate()
            try:
                pf_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pf_process.kill()
        terminate_ssm_session(pf_ssm_client, pf_session_id)

        console.print(f"\n[cyan]→ Removing temporary user '{username}'…[/]")
        with console.status("[cyan]Running PowerShell via SSM…[/]"):
            rm_ok, rm_stdout, rm_stderr = remove_rdp_user(session, region, instance["id"], username)
        if rm_ok and "SSM_RDP_USER_REMOVED" in rm_stdout:
            console.print("[green]✓ User removed. Session cleaned up.[/]")
        else:
            console.print(
                f"[yellow]⚠ Could not verify user removal. You may need to remove '{username}' manually.[/]"
            )
            if rm_stderr:
                console.print(f"[dim]{rm_stderr}[/]")

        if rdp_file:
            try:
                os.unlink(rdp_file)
            except OSError:
                pass

        if start_time is not None:
            duration = time.time() - start_time
            log_connection(profile, region, instance, "quick_rdp", duration_seconds=duration)
            console.print(f"\n[dim]RDP session closed. Duration: {int(duration)}s[/]")
