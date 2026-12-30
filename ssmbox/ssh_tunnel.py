"""Ephemeral SSM-SSH tunnels, direct scp file transfers, and Quick SFTP for Linux instances.

Mode A (default) spawns a temporary loopback-only ``sshd`` (``-f /tmp/.ssm-sshd-...``)
so ``/etc/ssh/sshd_config`` and every user's ``~/.ssh/authorized_keys`` remain untouched.
Mode B (fallback) appends a restricted, auto-expiring ed25519 key to an existing login
user's ``authorized_keys`` and removes it by exact marker on exit.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator
from typing import Any

import questionary
from rich.panel import Panel

from ssmbox.aws import create_session, make_client
from ssmbox.config import load_sftp_config, log_connection, save_history
from ssmbox.constants import GO_BACK, console
from ssmbox.helpers import (
    copy_to_clipboard,
    default_download_dir,
    format_size,
    platform_icon,
    prompt_go_back,
)
from ssmbox.port_forward import is_local_port_in_use
from ssmbox.shell import ignore_session_signals, start_ssm_session_cmd, terminate_ssm_session
from ssmbox.transfer import clean_path_input

SFTP_PUBKEY_RE = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/=]+$")
SFTP_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]*$")

SFTP_KEYOPTS_BODY = r'''
set -u
SSHD_BIN="$(command -v sshd 2>/dev/null || echo /usr/sbin/sshd)"
SSH_VER=$( { "$SSHD_BIN" -V 2>&1; ssh -V 2>&1; } | sed -n 's/.*OpenSSH_\([0-9][0-9]*\)\.\([0-9][0-9]*\).*/\1 \2/p' | head -n 1)
SSH_NUM=0
case "$SSH_VER" in
    [0-9]*" "[0-9]*) SSH_NUM=$(( ${SSH_VER% *} * 100 + ${SSH_VER#* } )) ;;
esac
echo "SSM_SFTP_SSHD_VERSION:$SSH_NUM"
EXP_IN_KEY=0
if [ "$HARDEN" = "1" ] && [ "$SSH_NUM" -ge 707 ]; then
    EXP=$(date -d "+${TTL_MIN} minutes" +%Y%m%d%H%M%S 2>/dev/null || true)
    case "$EXP" in
        [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]) ;;
        *) EXP="" ;;
    esac
    if [ -n "$EXP" ]; then
        OPTS='restrict,expiry-time="'"$EXP"'"'
        EXP_IN_KEY=1
    else
        OPTS='restrict'
    fi
elif [ "$HARDEN" = "1" ] && [ "$SSH_NUM" -ge 702 ]; then
    OPTS='restrict'
else
    OPTS='no-pty,no-X11-forwarding,no-agent-forwarding,no-port-forwarding'
fi
'''

SFTP_INJECT_BODY = SFTP_KEYOPTS_BODY + r'''
if [ "${EPHEMERAL_SSHD:-1}" = "1" ]; then
    if [ -x "$SSHD_BIN" ] && command -v ssh-keygen >/dev/null 2>&1; then
        EPH_USER="root"
        if [ -n "$FORCED_USER" ] && getent passwd "$FORCED_USER" >/dev/null 2>&1; then
            EPH_USER="$FORCED_USER"
        fi
        EPH_DIR="/tmp/.ssm-sshd-$MARKER"
        mkdir -p "$EPH_DIR" && chmod 755 "$EPH_DIR"
        mkdir -p /run/sshd /var/run/sshd 2>/dev/null || true
        if ssh-keygen -t ed25519 -f "$EPH_DIR/host_key" -N "" -q 2>/dev/null; then
            chmod 600 "$EPH_DIR/host_key"
            printf '%s %s %s\n' "$OPTS" "$PUBKEY" "$MARKER" > "$EPH_DIR/authorized_keys"
            chmod 644 "$EPH_DIR/authorized_keys"
            SSHD_LOG_ARGS=""
            if [ "$SSH_NUM" -ge 603 ]; then SSHD_LOG_ARGS="-E $EPH_DIR/sshd.log"; fi
            STARTED_PORT=""
            for RPORT in 22022 22023 22024 22025 22026; do
                cat > "$EPH_DIR/sshd_config" <<EOF
Port $RPORT
ListenAddress 127.0.0.1
HostKey $EPH_DIR/host_key
AuthorizedKeysFile $EPH_DIR/authorized_keys
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
PermitRootLogin prohibit-password
AllowUsers $EPH_USER root
StrictModes no
LogLevel DEBUG1
Subsystem sftp internal-sftp
PidFile $EPH_DIR/sshd.pid
EOF
                "$SSHD_BIN" -f "$EPH_DIR/sshd_config" $SSHD_LOG_ARGS </dev/null >/dev/null 2>&1 || true
                sleep 0.2
                if [ -s "$EPH_DIR/sshd.pid" ] && kill -0 "$(cat "$EPH_DIR/sshd.pid")" 2>/dev/null; then
                    STARTED_PORT="$RPORT"
                    break
                fi
            done
            if [ -n "$STARTED_PORT" ]; then
                TTL_SEC=$((TTL_MIN * 60))
                nohup sh -c "sleep $TTL_SEC; [ -f '$EPH_DIR/sshd.pid' ] && kill \$(cat '$EPH_DIR/sshd.pid') 2>/dev/null; rm -rf '$EPH_DIR'" </dev/null >/dev/null 2>&1 &
                echo "SSM_SFTP_EPHEMERAL_PORT:$STARTED_PORT"
                echo "SSM_SFTP_SSHD_PRESENT"
                echo "SSM_SFTP_KEY_ADDED:$EPH_USER"
                exit 0
            fi
        fi
        rm -rf "$EPH_DIR" 2>/dev/null || true
    fi
fi

U=""
if [ -n "$FORCED_USER" ]; then
    if getent passwd "$FORCED_USER" >/dev/null 2>&1; then U="$FORCED_USER"; fi
else
    for c in $CANDIDATES; do
        if getent passwd "$c" >/dev/null 2>&1; then U="$c"; break; fi
    done
fi
if [ -z "$U" ]; then echo "SSM_SFTP_NO_USER"; exit 0; fi

PW=$(getent passwd "$U")
HOME_DIR=$(echo "$PW" | cut -d: -f6)
SHELL_=$(echo "$PW" | cut -d: -f7)
case "$SHELL_" in
    */nologin|*/false|"") echo "SSM_SFTP_NO_SHELL:$U"; exit 0 ;;
esac
if [ ! -d "$HOME_DIR" ]; then echo "SSM_SFTP_NO_HOME:$U"; exit 0; fi

SSH_DIR="$HOME_DIR/.ssh"
AK="$SSH_DIR/authorized_keys"
GRP=$(id -gn "$U")

if [ ! -d "$SSH_DIR" ]; then
    mkdir -p "$SSH_DIR" && chmod 700 "$SSH_DIR" && chown "$U:$GRP" "$SSH_DIR"
    if command -v restorecon >/dev/null 2>&1; then restorecon -F "$SSH_DIR" 2>/dev/null || true; fi
fi
if [ ! -f "$AK" ]; then
    touch "$AK" && chmod 600 "$AK" && chown "$U:$GRP" "$AK"
    if command -v restorecon >/dev/null 2>&1; then restorecon -F "$AK" 2>/dev/null || true; fi
fi

if ! grep -qF "$MARKER" "$AK" 2>/dev/null; then
    if [ -s "$AK" ] && [ -n "$(tail -c 1 "$AK")" ]; then echo >> "$AK"; fi
    printf '%s %s %s\n' "$OPTS" "$PUBKEY" "$MARKER" >> "$AK"
    if [ "$EXP_IN_KEY" != "1" ]; then
        TTL_SEC=$((TTL_MIN * 60))
        nohup sh -c "sleep $TTL_SEC; grep -qF '$MARKER' '$AK' 2>/dev/null || exit 0; T=\$(mktemp) || exit 0; grep -vF '$MARKER' '$AK' > \"\$T\"; rc=\$?; [ \$rc -le 1 ] && cat \"\$T\" > '$AK'; rm -f \"\$T\"" </dev/null >/dev/null 2>&1 &
    fi
fi

if pgrep -x sshd >/dev/null 2>&1; then echo "SSM_SFTP_SSHD_PRESENT"; else echo "SSM_SFTP_SSHD_ABSENT"; fi
if grep -qF "$MARKER" "$AK" 2>/dev/null; then echo "SSM_SFTP_KEY_ADDED:$U"; else echo "SSM_SFTP_ADD_FAILED:$U"; fi
'''

SFTP_REMOVE_BODY = r'''
set -u
EPH_DIR="/tmp/.ssm-sshd-$MARKER"
if [ -d "$EPH_DIR" ]; then
    if [ -f "$EPH_DIR/sshd.pid" ]; then
        kill "$(cat "$EPH_DIR/sshd.pid")" 2>/dev/null || true
    fi
    pkill -f "$EPH_DIR/sshd_config" 2>/dev/null || true
    rm -rf "$EPH_DIR" 2>/dev/null || true
fi
if ! getent passwd "$U" >/dev/null 2>&1; then
    if [ ! -d "$EPH_DIR" ]; then echo "SSM_SFTP_KEY_REMOVED"; else echo "SSM_SFTP_REMOVE_FAILED"; fi
    exit 0
fi
AK="$(getent passwd "$U" | cut -d: -f6)/.ssh/authorized_keys"
if [ ! -f "$AK" ] || ! grep -qF "$MARKER" "$AK" 2>/dev/null; then
    if [ ! -d "$EPH_DIR" ]; then echo "SSM_SFTP_KEY_REMOVED"; else echo "SSM_SFTP_REMOVE_FAILED"; fi
    exit 0
fi
TMP=$(mktemp) || { echo "SSM_SFTP_REMOVE_FAILED_MKTEMP"; exit 0; }
grep -vF "$MARKER" "$AK" > "$TMP" 2>/dev/null
rc=$?
if [ "$rc" -gt 1 ]; then rm -f "$TMP"; echo "SSM_SFTP_REMOVE_FAILED_GREP"; exit 0; fi
cat "$TMP" > "$AK"
rm -f "$TMP"
if [ -d "$EPH_DIR" ] || grep -qF "$MARKER" "$AK" 2>/dev/null; then echo "SSM_SFTP_REMOVE_FAILED"; else echo "SSM_SFTP_KEY_REMOVED"; fi
'''

_SSH_CLIENT_OPTS = [
    "-o", "StrictHostKeyChecking=no",
    "-o", f"UserKnownHostsFile={os.devnull}",
    "-o", "IdentitiesOnly=yes",
    "-o", "BatchMode=yes",
    "-o", "LogLevel=ERROR",
]

_SSH_FATAL_RESULTS = ("auth", "connect", "interrupted")


def run_ssm_shell(
    session: Any,
    region: str,
    instance_id: str,
    script: str,
    timeout: int = 30,
) -> tuple[bool, str, str]:
    """Run a POSIX shell script on a Linux instance via SSM. Returns ``(ok, stdout, stderr)``."""
    try:
        ssm_client = make_client(session, "ssm", region_name=region)
        resp = ssm_client.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Parameters={"commands": [script], "executionTimeout": [str(int(timeout))]},
            TimeoutSeconds=max(30, int(timeout)),
        )
        command_id = resp["Command"]["CommandId"]

        result = None
        not_found = getattr(getattr(ssm_client, "exceptions", None), "InvocationDoesNotExist", None)
        deadline = time.time() + timeout + 15
        while time.time() < deadline:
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


def generate_sftp_keypair(marker: str) -> tuple[str | None, str | None]:
    """Generate an ephemeral ed25519 keypair in a private ``0700`` temp directory."""
    if shutil.which("ssh-keygen") is None:
        return None, None
    tmpdir = tempfile.mkdtemp(prefix="ssmbox_sftp_")
    priv = os.path.join(tmpdir, "id_ed25519")
    try:
        subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-f", priv, "-N", "", "-C", marker, "-q"],
            check=True,
            capture_output=True,
        )
        if os.name != "nt":
            os.chmod(priv, 0o600)
        with open(priv + ".pub", encoding="utf-8") as handle:
            pub_full = handle.read().strip()
        pub_body = " ".join(pub_full.split()[:2])
        return priv, pub_body
    except Exception:
        shutil.rmtree(tmpdir, ignore_errors=True)
        return None, None


def inject_sftp_key(
    session: Any,
    region: str,
    instance_id: str,
    pub_body: str,
    marker: str,
    ttl_min: int,
    candidates: list[str],
    forced_user: str,
    harden: bool = True,
    ephemeral_sshd: bool = True,
) -> tuple[bool, str, str, str]:
    """Start ephemeral loopback ``sshd`` or inject a temporary key via SSM."""
    if not SFTP_PUBKEY_RE.match(pub_body or ""):
        return False, "", "", "Generated public key failed validation"
    if forced_user and not SFTP_USER_RE.match(forced_user):
        return False, "", "", f"Invalid forced_user: {forced_user!r}"
    safe_users = [u for u in (candidates or []) if SFTP_USER_RE.match(u)]

    header = (
        f"MARKER='{marker}'\n"
        f"PUBKEY='{pub_body}'\n"
        f"TTL_MIN='{int(ttl_min)}'\n"
        f"CANDIDATES='{' '.join(safe_users)}'\n"
        f"FORCED_USER='{forced_user or ''}'\n"
        f"HARDEN='{1 if harden else 0}'\n"
        f"EPHEMERAL_SSHD='{1 if ephemeral_sshd else 0}'\n"
    )
    success, stdout, stderr = run_ssm_shell(session, region, instance_id, header + SFTP_INJECT_BODY)
    resolved_user = ""
    for line in stdout.splitlines():
        if line.startswith("SSM_SFTP_KEY_ADDED:"):
            resolved_user = line.split(":", 1)[1].strip()
    ok = success and "SSM_SFTP_KEY_ADDED:" in stdout
    return ok, resolved_user, stdout, stderr


def remove_sftp_key(
    session: Any,
    region: str,
    instance_id: str,
    marker: str,
    resolved_user: str,
) -> tuple[bool, str, str]:
    """Stop ephemeral sshd and/or remove the injected key by exact marker via SSM."""
    if not SFTP_USER_RE.match(resolved_user or ""):
        return False, "", f"Invalid user for removal: {resolved_user!r}"
    header = f"MARKER='{marker}'\nU='{resolved_user}'\n"
    success, stdout, stderr = run_ssm_shell(session, region, instance_id, header + SFTP_REMOVE_BODY)
    ok = success and "SSM_SFTP_KEY_REMOVED" in stdout
    return ok, stdout, stderr


def find_available_sftp_port(preferred: int = 2222) -> int:
    for candidate in (preferred, 12222, 22222, 32222, 42222):
        in_use, _ = is_local_port_in_use(candidate)
        if not in_use:
            return candidate
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def parse_ephemeral_sshd_port(stdout: str | None) -> int | None:
    """Extract the ephemeral loopback sshd port from ``inject_sftp_key`` output."""
    for line in (stdout or "").splitlines():
        if line.startswith("SSM_SFTP_EPHEMERAL_PORT:"):
            port_str = line.split(":", 1)[1].strip()
            if port_str.isdigit():
                return int(port_str)
    return None


def classify_ssh_error(stderr: str | None, returncode: int = 1) -> str:
    """Classify a failed ssh/scp run: ``auth``, ``connect``, ``interrupted``, or ``other``."""
    text = stderr or ""
    if returncode < 0 or "Killed by signal 2" in text:
        return "interrupted"
    if "Permission denied (" in text or "Too many authentication failures" in text:
        return "auth"
    connect_signs = (
        "Connection refused",
        "Connection reset",
        "Connection timed out",
        "kex_exchange_identification",
        "Connection closed by",
    )
    if any(sign in text for sign in connect_signs):
        return "connect"
    return "other"


def ssh_login_check(local_port: int, key_path: str, user: str, timeout: int = 30) -> tuple[str, str]:
    """Verify SSH auth over the tunnel once before starting transfers."""
    if shutil.which("ssh") is None:
        return "ok", ""
    cmd = [
        "ssh",
        "-p",
        str(local_port),
        "-i",
        key_path,
        *_SSH_CLIENT_OPTS,
        "-o",
        "ConnectTimeout=15",
        f"{user}@localhost",
        "true",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return "connect", "timed out waiting for the SSH login"
    except OSError as exc:
        return "other", str(exc)
    err = (res.stderr or "").strip()
    if res.returncode == 0:
        return "ok", err
    return classify_ssh_error(err, res.returncode), err


def _report_ssh_login_failure(
    session: Any,
    region: str,
    instance: dict[str, Any],
    marker: str,
    ephemeral_port: int | None,
    inject_stdout: str,
    result: str,
    err: str,
) -> None:
    what = "rejected the temporary SSH key" if result == "auth" else "could not be reached through the tunnel"
    console.print(f"[red]✗ The temporary SSH endpoint on {instance['name']} {what}.[/]")
    if err:
        console.print(err, style="dim", markup=False, highlight=False)
    for line in (inject_stdout or "").splitlines():
        if line.startswith("SSM_SFTP_SSHD_VERSION:"):
            num = line.split(":", 1)[1].strip()
            if num.isdigit() and int(num) > 0:
                console.print(f"[dim]  Target OpenSSH version: {int(num) // 100}.{int(num) % 100}[/]")
    if not ephemeral_port:
        return
    log_script = (
        f"L='/tmp/.ssm-sshd-{marker}/sshd.log'; "
        'if [ -f "$L" ]; then '
        'O=$(grep -iE \'bad key|expire|authorized|Failed|refused|denied|error|fatal\' "$L" | tail -n 20); '
        'if [ -n "$O" ]; then echo "$O"; else tail -n 25 "$L"; fi; '
        "else echo '(no sshd log found)'; fi"
    )
    with console.status("[cyan]Fetching the temporary sshd log via SSM…[/]"):
        ok, stdout, _ = run_ssm_shell(session, region, instance["id"], log_script, timeout=30)
    if ok and stdout.strip():
        console.print(Panel(stdout.strip(), title="[yellow]temporary sshd log[/]", border_style="yellow"))


def _sftp_manual_removal_cmd(
    profile: str,
    region: str,
    instance_id: str,
    user: str,
    marker: str,
) -> str:
    inner = (
        f'D=/tmp/.ssm-sshd-{marker}; [ -f "$D/sshd.pid" ] && kill $(cat "$D/sshd.pid") 2>/dev/null; rm -rf "$D"; '
        f"U={user}; AK=$(getent passwd $U|cut -d: -f6)/.ssh/authorized_keys; "
        f'[ -f "$AK" ] && {{ T=$(mktemp); grep -vF \'{marker}\' "$AK" > "$T"; cat "$T" > "$AK"; rm -f "$T"; }}'
    )
    params = json.dumps({"commands": [inner]})
    return (
        f"aws ssm send-command --instance-ids {instance_id} --region {region} --profile {profile} "
        f"--document-name AWS-RunShellScript --parameters '{params}'"
    )


def cleanup_sftp(
    session: Any,
    region: str,
    instance: dict[str, Any],
    profile: str,
    marker: str,
    user: str,
    key_dir: str,
    start_time: float | None = None,
    mode_label: str = "quick_sftp",
) -> None:
    """Remove temporary remote SSH setup, delete local key dir, and log."""
    console.print(f"\n[cyan]→ Removing temporary SSH key / ephemeral sshd for '{user}'…[/]")
    with console.status("[cyan]Running shell command via SSM…[/]"):
        ok, _stdout, stderr = remove_sftp_key(session, region, instance["id"], marker, user)
    if ok:
        console.print("[green]✓ Temporary SSH setup removed. Session cleaned up.[/]")
    else:
        console.print(f"[bold yellow]⚠ COULD NOT CONFIRM key removal on {instance['name']}.[/]")
        console.print(f"[yellow]  User: {user}   Marker: {marker}[/]")
        console.print("[yellow]  The key auto-expires at its TTL regardless. To remove it now, run:[/]")
        console.print(f"[dim]  {_sftp_manual_removal_cmd(profile, region, instance['id'], user, marker)}[/]")
        if stderr:
            console.print(f"[dim]  {stderr}[/]")
    shutil.rmtree(key_dir, ignore_errors=True)
    duration = (time.time() - start_time) if start_time else None
    log_connection(profile, region, instance, mode_label, duration_seconds=duration)
    if start_time and duration is not None:
        console.print(f"[dim]SSH tunnel closed. Duration: {int(duration)}s[/]")


def wait_for_local_port(port: int, process: Any, timeout: float = 10.0) -> bool:
    """Wait until ``localhost:<port>`` accepts TCP connections or ``process`` exits."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.25)
    return process.poll() is None


def _stop_process(process: Any, timeout: int = 5) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()


@contextlib.contextmanager
def ssm_ssh_tunnel(
    profile: str,
    region: str,
    instance: dict[str, Any],
    config: dict[str, Any] | None = None,
    mode_label: str = "ssh_file_transfer",
) -> Iterator[tuple[Any, Any, Any, Any, Any]]:
    """Context manager setting up an ephemeral loopback sshd + SSM port-forward tunnel."""
    sftp_cfg = load_sftp_config(config)
    marker = f"ssm-ssh-{uuid.uuid4().hex}"

    priv, pub_body = generate_sftp_keypair(marker)
    if not priv or not pub_body:
        console.print("[red]✗ 'ssh-keygen' not found (or key generation failed).[/]")
        console.print(
            "[yellow]  Install the OpenSSH client (macOS: preinstalled; Windows: 'OpenSSH Client' optional feature).[/]"
        )
        yield None, None, None, None, None
        return
    key_dir = os.path.dirname(priv)
    session = create_session(profile_name=profile, region_name=region)

    console.print(f"\n[cyan]→ Setting up temporary SSH endpoint on {instance['name']}…[/]")
    with console.status("[cyan]Running shell command via SSM…[/]"):
        ok, user, stdout, stderr = inject_sftp_key(
            session,
            region,
            instance["id"],
            pub_body,
            marker,
            sftp_cfg["key_ttl_minutes"],
            sftp_cfg["candidate_users"],
            sftp_cfg["default_user"],
            harden=sftp_cfg.get("harden_key", True),
            ephemeral_sshd=sftp_cfg.get("ephemeral_sshd", True),
        )
    if not ok:
        console.print("[red]✗ Failed to set up temporary SSH access.[/]")
        if "SSM_SFTP_NO_USER" in stdout:
            console.print(
                f"[yellow]  No suitable login user found (tried: {', '.join(sftp_cfg['candidate_users'])}). "
                "Set quick_sftp.default_user in config.yaml.[/]"
            )
        elif "SSM_SFTP_NO_SHELL" in stdout:
            console.print("[yellow]  The target user has no login shell.[/]")
        elif "SSM_SFTP_NO_HOME" in stdout:
            console.print("[yellow]  The target user has no home directory.[/]")
        if stderr:
            console.print(Panel(stderr, title="[red]stderr[/]", border_style="red"))
        shutil.rmtree(key_dir, ignore_errors=True)
        yield None, None, None, None, None
        return

    ephemeral_port = parse_ephemeral_sshd_port(stdout)
    if ephemeral_port:
        remote_port = str(ephemeral_port)
        console.print(
            f"[green]✓ Ephemeral loopback sshd started on 127.0.0.1:{remote_port} as '{user}' "
            f"(/etc/ssh/sshd_config untouched, auto-expires in {sftp_cfg['key_ttl_minutes']} min).[/]"
        )
    else:
        remote_port = str(sftp_cfg["remote_port"])
        console.print(
            f"[green]✓ Temporary key added for user '{user}' "
            f"(auto-expires in {sftp_cfg['key_ttl_minutes']} min).[/]"
        )
        if "SSM_SFTP_SSHD_ABSENT" in stdout:
            console.print(
                "[yellow]⚠ sshd does not appear to be running on this host — SSH transfer may fail. "
                "ssmbox will not start system sshd automatically.[/]"
            )

    log_connection(profile, region, instance, f"{mode_label}:inject:{user}:{marker}")

    local_port = find_available_sftp_port(sftp_cfg["local_port_base"])
    console.print(f"[cyan]→ Starting SSM SSH tunnel localhost:{local_port} → {instance['name']}:{remote_port}…[/]")

    try:
        pf_cmd, pf_session_id, pf_ssm_client = start_ssm_session_cmd(
            profile,
            region,
            instance["id"],
            document_name="AWS-StartPortForwardingSession",
            parameters={"portNumber": [remote_port], "localPortNumber": [str(local_port)]},
            session=session,
        )
    except Exception as exc:
        console.print(f"[red]✗ Failed to start SSM SSH tunnel: {exc}[/]")
        cleanup_sftp(session, region, instance, profile, marker, user, key_dir, mode_label=mode_label)
        yield None, None, None, None, None
        return

    pf_process = subprocess.Popen(pf_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    with console.status("[cyan]Waiting for SSM tunnel to become ready…[/]"):
        ready = wait_for_local_port(local_port, pf_process, timeout=10.0)

    if not ready or pf_process.poll() is not None:
        console.print("[red]✗ Port forwarding process exited unexpectedly.[/]")
        terminate_ssm_session(pf_ssm_client, pf_session_id)
        cleanup_sftp(session, region, instance, profile, marker, user, key_dir, mode_label=mode_label)
        yield None, None, None, None, None
        return

    console.print("[green]✓ SSM SSH tunnel active.[/]")

    with console.status("[cyan]Checking SSH login over the tunnel…[/]"):
        login_result, login_err = ssh_login_check(local_port, priv, user)
    if login_result in ("auth", "connect"):
        _report_ssh_login_failure(
            session, region, instance, marker, ephemeral_port, stdout, login_result, login_err
        )
        _stop_process(pf_process)
        terminate_ssm_session(pf_ssm_client, pf_session_id)
        cleanup_sftp(session, region, instance, profile, marker, user, key_dir, mode_label=mode_label)
        yield None, None, None, None, None
        return
    if login_result == "ok":
        console.print(f"[green]✓ SSH login as '{user}' works.[/]")
    else:
        console.print("[yellow]⚠ SSH login check was inconclusive; trying the transfer anyway.[/]")
        if login_err:
            console.print(login_err, style="dim", markup=False, highlight=False)

    save_history(profile, region, instance)
    start_time = time.time()

    try:
        yield session, user, local_port, priv, pf_process
    finally:
        _stop_process(pf_process)
        terminate_ssm_session(pf_ssm_client, pf_session_id)
        cleanup_sftp(
            session,
            region,
            instance,
            profile,
            marker,
            user,
            key_dir,
            start_time=start_time,
            mode_label=mode_label,
        )


def run_scp(local_port: int, key_path: str, src: str, dst: str, legacy_scp: bool = False) -> str:
    """Run ``scp -r`` between ``src`` and ``dst``. Returns ``'ok'`` or a classified error string."""
    cmd = ["scp", "-r", "-P", str(local_port), "-i", key_path, *_SSH_CLIENT_OPTS]
    if legacy_scp:
        cmd.append("-O")
    cmd.extend([src, dst])

    try:
        with ignore_session_signals():
            res = subprocess.run(cmd, stderr=subprocess.PIPE, text=True, errors="replace")
    except KeyboardInterrupt:
        return "interrupted"
    err = (res.stderr or "").strip()
    if err:
        console.print(err, style="dim", markup=False, highlight=False)
    if res.returncode == 0:
        return "ok"
    return classify_ssh_error(err, res.returncode)


def scp_with_fallback(local_port: int, key_path: str, src: str, dst: str) -> str:
    """Run scp (SFTP protocol by default on OpenSSH >= 9.0), retrying with ``-O`` on non-fatal errors."""
    result = run_scp(local_port, key_path, src, dst, legacy_scp=False)
    if result == "ok" or result in _SSH_FATAL_RESULTS:
        return result
    return run_scp(local_port, key_path, src, dst, legacy_scp=True)


def _print_scp_fatal(result: str, config: dict[str, Any] | None) -> None:
    ttl = load_sftp_config(config)["key_ttl_minutes"]
    if result == "auth":
        console.print(
            f"[red]✗ The server rejected the temporary SSH key. It expires {ttl} min after the "
            "tunnel opens — start a fresh transfer if it has elapsed.[/]"
        )
    elif result == "connect":
        console.print(
            f"[red]✗ The temporary SSH endpoint is not reachable (tunnel closed or {ttl}-min TTL expired).[/]"
        )
    elif result == "interrupted":
        console.print("[yellow]Transfer cancelled.[/]")


def _path_total_size(path: str) -> int:
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for root, _, files in os.walk(path):
        for fname in files:
            try:
                total += os.path.getsize(os.path.join(root, fname))
            except OSError:
                pass
    return total


def upload_file_ssh(
    config: dict[str, Any] | None,
    profile: str,
    region: str,
    instance: dict[str, Any],
    tunnel: tuple[Any, Any, Any, Any, Any] | None = None,
    local_path: str | None = None,
    remote_dir: str | None = None,
) -> bool:
    """Upload a local file or directory to a remote Linux instance over SSM SSH (via ``scp``)."""
    if shutil.which("scp") is None:
        console.print("[red]✗ 'scp' client not found on PATH. Install the OpenSSH client.[/]")
        return False

    if not local_path:
        raw_local = questionary.text(
            "Local file or folder path to upload:",
            validate=lambda v: os.path.exists(os.path.expanduser(clean_path_input(v))) or "Path not found",
        ).ask()
        if not raw_local:
            return False
        local_path = os.path.expanduser(clean_path_input(raw_local))
    else:
        local_path = os.path.expanduser(clean_path_input(local_path))
        if not os.path.exists(local_path):
            console.print(f"[red]✗ Local path not found: {local_path}[/]")
            return False

    if remote_dir is None:
        remote_dir = questionary.text("Remote destination directory:", default="/tmp").ask()
        if remote_dir is None:
            return False
    remote_dir = clean_path_input(remote_dir) or "/tmp"

    clean_local = local_path.rstrip("/\\") or local_path
    basename = os.path.basename(clean_local)
    remote_target = f"{remote_dir.rstrip('/')}/{basename}" if remote_dir != "/" else f"/{basename}"

    def _do_upload(session: Any, user: str, local_port: int, key_path: str) -> bool:
        console.print(f"\n[cyan]→ Uploading '{basename}' to {instance['name']}:{remote_target} via SSM SSH…[/]")
        log_connection(profile, region, instance, f"ssh_upload:{basename}")

        result = scp_with_fallback(local_port, key_path, clean_local, f"{user}@localhost:{remote_target}")
        if result == "ok":
            console.print(f"[green]✓ Delivered to {instance['name']}:{remote_target}[/]")
            return True
        if result in _SSH_FATAL_RESULTS:
            _print_scp_fatal(result, config)
            return False

        stage_id = uuid.uuid4().hex[:8]
        stage_path = f"/tmp/.ssm-upload-{stage_id}-{basename}"
        console.print(
            f"[dim]Direct write to '{remote_dir}' as '{user}' failed; uploading to /tmp and "
            "moving into place via SSM…[/]"
        )
        result = scp_with_fallback(local_port, key_path, clean_local, f"{user}@localhost:{stage_path}")
        if result != "ok":
            _print_scp_fatal(result, config)
            console.print("[red]✗ Upload over SSM SSH failed.[/]")
            return False

        esc_dir = remote_dir.replace("'", "'\\''")
        esc_target = remote_target.replace("'", "'\\''")
        esc_stage = stage_path.replace("'", "'\\''")
        move_script = (
            "set -e\n"
            f"mkdir -p '{esc_dir}'\n"
            f"rm -rf '{esc_target}'\n"
            f"mv '{esc_stage}' '{esc_target}'\n"
            "echo 'SSM_STAGE_MOVE_OK'\n"
        )
        with console.status(f"[cyan]Moving staged path to {remote_target} on {instance['name']}…[/]"):
            ok, stdout, stderr = run_ssm_shell(session, region, instance["id"], move_script, timeout=120)
        if ok and "SSM_STAGE_MOVE_OK" in stdout:
            console.print(f"[green]✓ Delivered to {instance['name']}:{remote_target}[/]")
            return True
        console.print(f"[red]✗ Failed to move staged upload to {remote_target}.[/]")
        if stderr:
            console.print(Panel(stderr, title="[red]stderr[/]", border_style="red"))
        run_ssm_shell(session, region, instance["id"], f"rm -rf '{esc_stage}'", timeout=30)
        return False

    if tunnel is not None:
        session, user, local_port, key_path, _ = tunnel
        return _do_upload(session, user, local_port, key_path)

    with ssm_ssh_tunnel(profile, region, instance, config=config, mode_label="ssh_upload") as tun:
        session, user, local_port, key_path, _ = tun
        if not session:
            return False
        return _do_upload(session, user, local_port, key_path)


def download_file_ssh(
    config: dict[str, Any] | None,
    profile: str,
    region: str,
    instance: dict[str, Any],
    tunnel: tuple[Any, Any, Any, Any, Any] | None = None,
    remote_path: str | None = None,
    local_dir: str | None = None,
) -> bool:
    """Download a file or directory from a remote Linux instance over SSM SSH (via ``scp``)."""
    if shutil.which("scp") is None:
        console.print("[red]✗ 'scp' client not found on PATH. Install the OpenSSH client.[/]")
        return False

    if not remote_path:
        raw_remote = questionary.text("Remote file or folder path to download:").ask()
        if not raw_remote or not clean_path_input(raw_remote):
            return False
        remote_path = clean_path_input(raw_remote)
    else:
        remote_path = clean_path_input(remote_path)

    if not local_dir:
        raw_local_dir = questionary.text(
            "Local destination directory:",
            default=default_download_dir(),
            validate=lambda v: os.path.isdir(os.path.expanduser(clean_path_input(v))) or "Directory not found",
        ).ask()
        if raw_local_dir is None:
            return False
        local_dir = os.path.expanduser(clean_path_input(raw_local_dir))
    else:
        local_dir = os.path.expanduser(clean_path_input(local_dir))
        if not os.path.isdir(local_dir):
            console.print(f"[red]✗ Local directory not found: {local_dir}[/]")
            return False

    clean_remote = remote_path.rstrip("/") or "/"
    basename = os.path.basename(clean_remote) or f"download-{instance.get('name', 'instance')}"
    local_target = os.path.join(local_dir, basename)

    if os.path.exists(local_target) and not questionary.confirm(
        f"'{local_target}' already exists. Overwrite?", default=True
    ).ask():
        return False

    def _do_download(session: Any, user: str, local_port: int, key_path: str) -> bool:
        console.print(f"\n[cyan]→ Downloading {instance['name']}:{clean_remote} to {local_target} via SSM SSH…[/]")
        log_connection(profile, region, instance, f"ssh_download:{basename}")

        result = scp_with_fallback(local_port, key_path, f"{user}@localhost:{clean_remote}", local_target)
        if result == "ok":
            size_str = f" ({format_size(_path_total_size(local_target))})" if os.path.exists(local_target) else ""
            console.print(f"[green]✓ Saved to {local_target}{size_str}[/]")
            return True
        if result in _SSH_FATAL_RESULTS:
            _print_scp_fatal(result, config)
            return False

        stage_id = uuid.uuid4().hex[:8]
        stage_dir = f"/tmp/.ssm-download-{stage_id}"
        stage_target = f"{stage_dir}/{basename}"
        esc_remote = clean_remote.replace("'", "'\\''")
        esc_stage_dir = stage_dir.replace("'", "'\\''")
        esc_stage_target = stage_target.replace("'", "'\\''")

        console.print(
            f"[dim]Direct read of '{clean_remote}' as '{user}' failed; staging readable copy via SSM…[/]"
        )
        stage_script = (
            "set -e\n"
            f"if [ ! -e '{esc_remote}' ]; then echo 'SSM_STAGE_MISSING' >&2; exit 1; fi\n"
            f"mkdir -p '{esc_stage_dir}'\n"
            f"cp -a '{esc_remote}' '{esc_stage_target}'\n"
            f"chown -R '{user}' '{esc_stage_dir}'\n"
            f"chmod -R u+rX '{esc_stage_dir}'\n"
            "echo 'SSM_STAGE_COPY_OK'\n"
        )
        try:
            with console.status(f"[cyan]Preparing readable copy on {instance['name']}…[/]"):
                ok, stdout, stderr = run_ssm_shell(session, region, instance["id"], stage_script, timeout=300)
            if not ok or "SSM_STAGE_COPY_OK" not in stdout:
                if "SSM_STAGE_MISSING" in stderr:
                    console.print(f"[red]✗ Remote path '{clean_remote}' does not exist on {instance['name']}.[/]")
                else:
                    console.print(f"[red]✗ Could not stage '{clean_remote}' on {instance['name']}.[/]")
                    if stderr:
                        console.print(Panel(stderr, title="[red]stderr[/]", border_style="red"))
                return False

            result = scp_with_fallback(local_port, key_path, f"{user}@localhost:{stage_target}", local_target)
            if result == "ok":
                size_str = f" ({format_size(_path_total_size(local_target))})" if os.path.exists(local_target) else ""
                console.print(f"[green]✓ Saved to {local_target}{size_str}[/]")
                return True
            _print_scp_fatal(result, config)
            console.print("[red]✗ Download over SSM SSH failed.[/]")
            return False
        finally:
            run_ssm_shell(session, region, instance["id"], f"rm -rf '{esc_stage_dir}'", timeout=30)

    if tunnel is not None:
        session, user, local_port, key_path, _ = tunnel
        return _do_download(session, user, local_port, key_path)

    with ssm_ssh_tunnel(profile, region, instance, config=config, mode_label="ssh_download") as tun:
        session, user, local_port, key_path, _ = tun
        if not session:
            return False
        return _do_download(session, user, local_port, key_path)


def ssh_file_transfer(
    config: dict[str, Any] | None,
    profile: str,
    region: str,
    instance: dict[str, Any],
) -> None:
    """Interactive file/folder upload & download loop over a single ephemeral SSM SSH tunnel."""
    plat = platform_icon(instance)
    console.print(f"\n[cyan]⚡ Quick File Transfer (SSM SSH) with {plat} {instance['name']} ({instance['id']})[/]")

    direction = prompt_go_back(
        [
            questionary.Choice("⬆ Upload file or folder (local → instance)", value="upload"),
            questionary.Choice("⬇ Download file or folder (instance → local)", value="download"),
        ],
        "Transfer direction:",
    )
    if direction is None or direction == GO_BACK:
        return

    with ssm_ssh_tunnel(profile, region, instance, config=config, mode_label="ssh_file_transfer") as tun:
        session, _user, _local_port, _key_path, pf_process = tun
        if not session:
            return

        while True:
            if pf_process.poll() is not None:
                console.print("[red]✗ SSM SSH tunnel closed unexpectedly.[/]")
                break

            if direction == "upload":
                upload_file_ssh(config, profile, region, instance, tunnel=tun)
            else:
                download_file_ssh(config, profile, region, instance, tunnel=tun)

            if pf_process.poll() is not None:
                break

            next_action = questionary.select(
                "Transfer complete — what next?",
                choices=[
                    questionary.Choice("✓ Done (close tunnel & clean up temporary SSH key)", value="done"),
                    questionary.Choice("⬆ Upload another file/folder (reuse active tunnel)", value="upload"),
                    questionary.Choice("⬇ Download another file/folder (reuse active tunnel)", value="download"),
                ],
            ).ask()
            if next_action in (None, "done"):
                break
            direction = next_action


def _print_sftp_details(user: str, local_port: int, key_path: str) -> None:
    sftp_cmd = (
        f"sftp -P {local_port} -i {key_path} "
        f"-o StrictHostKeyChecking=no -o UserKnownHostsFile={os.devnull} "
        f"-o IdentitiesOnly=yes {user}@localhost"
    )
    console.print("\n[bold]SFTP connection details:[/]")
    console.print("[dim]   Host:        localhost[/]")
    console.print(f"[dim]   Port:        {local_port}[/]")
    console.print(f"[dim]   User:        {user}[/]")
    console.print(f"[dim]   Private key: {key_path}[/]")
    console.print("[dim]   Host key:    accept any (the SSM tunnel is already authenticated)[/]")
    if copy_to_clipboard(sftp_cmd):
        console.print("[green]📋 sftp command copied to clipboard.[/]")
    else:
        console.print(f"[yellow]📋 sftp command (copy manually):[/] {sftp_cmd}")


def _launch_cli_sftp(user: str, local_port: int, key_path: str) -> None:
    if shutil.which("sftp") is None:
        console.print("[yellow]⚠ 'sftp' client not found on PATH. Use a GUI client or the printed command.[/]")
        return
    cmd = [
        "sftp",
        "-P",
        str(local_port),
        "-i",
        key_path,
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        f"UserKnownHostsFile={os.devnull}",
        "-o",
        "IdentitiesOnly=yes",
        f"{user}@localhost",
    ]
    console.print(f"[cyan]→ Opening sftp ({user}@localhost:{local_port})… type 'bye' or Ctrl+D to return.[/]")
    try:
        with ignore_session_signals():
            subprocess.run(cmd)
    except KeyboardInterrupt:
        pass


def _launch_gui_sftp(
    user: str,
    local_port: int,
    key_path: str,
    gui_clients: dict[str, list[str]],
) -> None:
    system = platform.system()
    launched = False
    if system == "Darwin":
        for app in gui_clients.get("darwin", []):
            try:
                res = subprocess.run(["open", "-a", app], capture_output=True, text=True)
            except Exception:
                continue
            if res.returncode == 0:
                console.print(f"[green]→ Opened {app}.[/]")
                console.print(
                    f"[dim]   In {app}: connect via SFTP to localhost:{local_port} as '{user}' "
                    "using the private key printed above.[/]"
                )
                launched = True
                break
    elif system == "Windows":
        url = f"sftp://{user}@localhost:{local_port}/"
        for app in gui_clients.get("windows", []):
            exe = shutil.which(app) or shutil.which(app + ".exe")
            if exe:
                try:
                    if app.lower().startswith("winscp"):
                        subprocess.Popen([exe, url, f"-privatekey={key_path}", "-hostkey=*"])
                    else:
                        subprocess.Popen([exe, url])
                    console.print(f"[green]→ Launched {app}.[/]")
                    launched = True
                    break
                except Exception:
                    continue
    else:
        try:
            subprocess.Popen(["xdg-open", f"sftp://{user}@localhost:{local_port}/"])
            launched = True
        except Exception:
            pass
    if not launched:
        console.print("[yellow]⚠ Could not auto-launch a GUI client. Use the connection details above.[/]")


def quick_sftp(
    profile: str,
    region: str,
    instance: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> None:
    """Full Quick SFTP workflow over an ephemeral SSM SSH tunnel."""
    plat = platform_icon(instance)
    console.print(f"\n[cyan]🐧 Quick SFTP to {plat} {instance['name']} ({instance['id']})[/]")

    sftp_cfg = load_sftp_config(config)
    with ssm_ssh_tunnel(profile, region, instance, config=config, mode_label="quick_sftp") as tun:
        session, user, local_port, priv, pf_process = tun
        if not session:
            return
        try:
            _print_sftp_details(user, local_port, priv)
            while True:
                if pf_process.poll() is not None:
                    console.print("[red]✗ Tunnel closed unexpectedly.[/]")
                    break
                choice = questionary.select(
                    "Quick SFTP — tunnel is up:",
                    choices=[
                        questionary.Choice("⬆ Quick upload file/folder (local → instance)", value="upload"),
                        questionary.Choice("⬇ Quick download file/folder (instance → local)", value="download"),
                        questionary.Choice("📂 Open CLI sftp", value="cli"),
                        questionary.Choice("🖥  Open GUI client", value="gui"),
                        questionary.Choice("ℹ  Show connection details again", value="show"),
                        questionary.Choice("✓ Done (disconnect & clean up)", value="done"),
                    ],
                ).ask()
                if choice in (None, "done"):
                    break
                if choice == "upload":
                    upload_file_ssh(config, profile, region, instance, tunnel=tun)
                elif choice == "download":
                    download_file_ssh(config, profile, region, instance, tunnel=tun)
                elif choice == "cli":
                    _launch_cli_sftp(user, local_port, priv)
                elif choice == "gui":
                    _launch_gui_sftp(user, local_port, priv, sftp_cfg.get("gui_clients", {}))
                elif choice == "show":
                    _print_sftp_details(user, local_port, priv)
        except KeyboardInterrupt:
            console.print("\n[cyan]Ctrl+C received. Cleaning up…[/]")
