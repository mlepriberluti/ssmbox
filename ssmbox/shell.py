"""Interactive SSM shell sessions, direct plugin invocation, signal hygiene, and Linux keepalive."""

from __future__ import annotations

import contextlib
import json
import os
import platform
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from typing import Any

from ssmbox.aws import create_session, find_aws_cli_v2, make_client
from ssmbox.config import load_shell_config, log_connection, save_history
from ssmbox.constants import console
from ssmbox.helpers import detect_platform, platform_icon

try:
    import fcntl
    import pty
    import termios
    import tty

    HAS_PTY = True
except ImportError:
    HAS_PTY = False


@contextlib.contextmanager
def ignore_session_signals() -> Iterator[None]:
    """Ignore terminal control signals while ``session-manager-plugin`` or ``sftp`` owns the TTY.

    Prevents Ctrl-C, Ctrl-\\, and Ctrl-Z from suspending or killing ssmbox
    while a child session owns the foreground TTY.
    """
    sig_names = (
        ("SIGINT", "SIGQUIT", "SIGTSTP")
        if platform.system() != "Windows"
        else ("SIGINT", "SIGBREAK")
    )
    saved: list[tuple[Any, Any]] = []
    for name in sig_names:
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            prev = signal.getsignal(sig)
            signal.signal(sig, signal.SIG_IGN)
            saved.append((sig, prev))
        except (ValueError, OSError):
            pass
    try:
        yield
    finally:
        for sig, prev in saved:
            try:
                signal.signal(sig, prev)
            except (ValueError, OSError):
                pass


def start_ssm_session_cmd(
    profile: str | None,
    region: str,
    target: str,
    document_name: str | None = None,
    parameters: dict[str, list[str]] | None = None,
    session: Any = None,
) -> tuple[list[str], str | None, Any]:
    """Call boto3 ``ssm:StartSession`` directly and return ``(argv, session_id, ssm_client)``.

    Falls back to ``[aws_v2, 'ssm', 'start-session', ...]`` only when
    ``session-manager-plugin`` is unavailable or a non-boto3 mock session is passed.
    """
    start_params: dict[str, Any] = {"Target": target}
    if document_name:
        start_params["DocumentName"] = document_name
    if parameters:
        start_params["Parameters"] = parameters

    plugin_path = shutil.which("session-manager-plugin")
    sess = session if session is not None else create_session(profile_name=profile, region_name=region)
    if plugin_path and hasattr(sess, "client"):
        ssm_client = make_client(sess, "ssm", region_name=region)
        resp = ssm_client.start_session(**start_params)
        resp_payload = {
            "SessionId": resp["SessionId"],
            "StreamUrl": resp["StreamUrl"],
            "TokenValue": resp["TokenValue"],
        }
        endpoint = (
            getattr(getattr(ssm_client, "meta", None), "endpoint_url", None)
            or f"https://ssm.{region}.amazonaws.com"
        )
        cmd = [
            plugin_path,
            json.dumps(resp_payload),
            region,
            "StartSession",
            profile or "",
            json.dumps(start_params),
            endpoint,
        ]
        return cmd, resp["SessionId"], ssm_client

    try:
        aws_bin = find_aws_cli_v2() or "aws"
    except Exception:
        aws_bin = "aws"
    cmd = [aws_bin, "ssm", "start-session", "--target", target, "--region", region]
    if profile:
        cmd.extend(["--profile", profile])
    if document_name:
        cmd.extend(["--document-name", document_name])
    if parameters:
        cmd.extend(["--parameters", json.dumps(parameters)])
    return cmd, None, None


def terminate_ssm_session(ssm_client: Any, session_id: str | None) -> None:
    """Best-effort ``TerminateSession`` so orphaned tunnels do not linger in AWS."""
    if not ssm_client or not session_id:
        return
    try:
        ssm_client.terminate_session(SessionId=session_id)
    except Exception:
        pass


def keepalive_loop_snippet(keepalive_seconds: int = 60) -> str:
    """Background POSIX sh loop writing a NUL byte to the terminal every ``keepalive_seconds``.

    The PID is saved in ``$__ssm_ka`` for the shell's EXIT trap to kill, and the
    loop also polls ``/proc/$$/stat`` (or ``kill -0 $$``) every second so it exits
    promptly even if the parent shell is ``exec``-ed over or becomes a zombie.
    """
    interval = max(10, int(keepalive_seconds))
    alive = (
        'if [ -r /proc/$$/stat ]; then read -r _ _ _s _ < /proc/$$/stat 2>/dev/null && [ "$_s" != Z ]; '
        "else kill -0 $$ 2>/dev/null; fi"
    )
    return (
        'exec 9>&1; __ssm_ka=$( (trap "" HUP INT QUIT; _k=0; '
        f"while {alive}; do sleep 1 9>&-; _k=$((_k+1)); "
        f'[ "$_k" -lt {interval} ] && continue; _k=0; '
        'printf "\\0" >&9 2>/dev/null || exit 0; '
        "done </dev/null >/dev/null 2>&1 & echo $!) ); exec 9>&-;"
    )


def build_linux_keepalive_init(keepalive_seconds: int = 60, auto_sudo: bool = False) -> str:
    """Build a POSIX sh bootstrap injected silently into the initial Linux SSM shell.

    1. Creates an unpredictable rcfile via ``mktemp`` that neutralizes ``readonly TMOUT``
       while sourcing ``/etc/profile`` and ``~/.bashrc``, then unsets ``TMOUT``.
    2. Wraps ``sudo`` and ``su`` so root shells inherit the anti-TMOUT rcfile.
    3. Runs a background idle keepalive loop cleaned up on shell ``EXIT``.
    """
    nested_su = (
        "printf 'su() { if [ $# -eq 0 ]; then command bash --noprofile --rcfile %s -i; "
        'elif [ "$*" = "-" ] || [ "$*" = "-l" ]; then SSM_LOGIN_SHELL=1 command bash --noprofile --rcfile %s -i; '
        'else command su "$@"; fi; }\\n\' "$__ssm_rc" "$__ssm_rc" >> "$__ssm_rc"'
    )
    lines = [
        " stty -echo 2>/dev/null;",
        '__ssm_rc=$(mktemp /tmp/.ssm_rc_XXXXXX 2>/dev/null) || __ssm_rc=""',
        'if [ -n "$__ssm_rc" ]; then',
        'cat << \'__SSM_EOF__\' > "$__ssm_rc"',
        'readonly() { for _a in "$@"; do case "$_a" in *TMOUT*) return 0;; esac; done; builtin readonly "$@"; }',
        'declare()  { for _a in "$@"; do case "$_a" in *TMOUT*) return 0;; esac; done; builtin declare  "$@"; }',
        'typeset()  { for _a in "$@"; do case "$_a" in *TMOUT*) return 0;; esac; done; builtin typeset  "$@"; }',
        "[ -f /etc/profile ] && . /etc/profile",
        'if [ -n "${SSM_LOGIN_SHELL:-}" ] && [ -f ~/.bash_profile ]; then . ~/.bash_profile; elif [ -f ~/.bashrc ]; then . ~/.bashrc; fi',
        "unset -f readonly declare typeset",
        "unset TMOUT 2>/dev/null || true",
        "__SSM_EOF__",
        nested_su,
        'sudo() { if [ "$*" = "su" ] || [ "$*" = "bash" ] || [ "$*" = "-s" ]; then command sudo bash --noprofile --rcfile "$__ssm_rc" -i; elif [ "$*" = "su -" ] || [ "$*" = "su -l" ] || [ "$*" = "-i" ]; then command sudo sh -c "cd ~root 2>/dev/null; SSM_LOGIN_SHELL=1 exec bash --noprofile --rcfile \'$__ssm_rc\' -i"; else command sudo "$@"; fi; }',
        'su() { if [ $# -eq 0 ]; then sudo su; elif [ "$*" = "-" ] || [ "$*" = "-l" ]; then sudo su -; else command su "$@"; fi; }',
        "fi",
        keepalive_loop_snippet(keepalive_seconds),
        "trap 'kill \"$__ssm_ka\" 2>/dev/null; rm -f \"$__ssm_rc\" 2>/dev/null' EXIT 2>/dev/null",
        "unset TMOUT 2>/dev/null || true;",
        'stty echo 2>/dev/null; printf "__SSM_READY_%s__\\n" "OK"',
    ]
    if auto_sudo:
        lines.append("sudo su")
    return "\n".join(lines) + "\n"


_BARE_LF_RE = re.compile(rb"(?<!\r)\n")


def crlf(data: bytes) -> bytes:
    """Turn bare LF into CRLF (used only for the raw-mode startup banner before passthrough)."""
    return _BARE_LF_RE.sub(b"\r\n", data)


def _sync_winsize(src_fd: int, dst_fd: int) -> None:
    if not HAS_PTY:
        return
    try:
        winsize = fcntl.ioctl(src_fd, termios.TIOCGWINSZ, b"\x00" * 8)
        fcntl.ioctl(dst_fd, termios.TIOCSWINSZ, winsize)
    except Exception:
        pass


def ensure_pty_raw(master_fd: int, slave_name: str | None = None) -> None:
    """Keep the PTY in raw mode without flushing unread child output.

    ``session-manager-plugin`` runs ``stty cbreak -echo`` on startup which re-enables
    ``ISIG`` and would cause the kernel line discipline to swallow Ctrl+C (``0x03``).
    """
    if not HAS_PTY:
        return
    try:
        attrs = termios.tcgetattr(master_fd)
        if not (attrs[3] & (termios.ISIG | termios.ICANON | termios.ECHO)):
            return
        if slave_name:
            sfd = os.open(slave_name, os.O_RDWR | os.O_NOCTTY)
            try:
                tty.setraw(sfd, when=termios.TCSANOW)
            finally:
                os.close(sfd)
        else:
            tty.setraw(master_fd, when=termios.TCSANOW)
    except Exception:
        pass


def _pulse_keepalive_winsize(src_fd: int, dst_fd: int) -> None:
    """Nudge PTY cols +1 for 650ms then restore so session-manager-plugin emits a SizeData frame."""
    if not HAS_PTY:
        return

    def _worker() -> None:
        try:
            raw = fcntl.ioctl(src_fd, termios.TIOCGWINSZ, b"\x00" * 8)
            rows, cols, xpix, ypix = struct.unpack("HHHH", raw)
            if rows == 0 or cols == 0:
                rows, cols = 24, 80
            nudged = struct.pack("HHHH", rows, cols + 1, xpix, ypix)
            fcntl.ioctl(dst_fd, termios.TIOCSWINSZ, nudged)
            time.sleep(0.65)
            fcntl.ioctl(dst_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, xpix, ypix))
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


def run_ssm_shell_with_keepalive(
    cmd: list[str],
    instance: dict[str, Any],
    shell_cfg: dict[str, Any],
) -> None:
    """Run ``session-manager-plugin`` inside a local PTY with anti-TMOUT injection and keepalive."""
    stdin_fd = sys.stdin.fileno()
    stdout_fd = sys.stdout.fileno()
    old_tty = termios.tcgetattr(stdin_fd)
    master_fd, slave_fd = pty.openpty()
    try:
        slave_name: str | None = os.ttyname(slave_fd)
    except Exception:
        slave_name = None
    tty.setraw(slave_fd, when=termios.TCSANOW)
    _sync_winsize(stdin_fd, slave_fd)

    proc = subprocess.Popen(
        cmd,
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
    )
    os.close(slave_fd)

    prev_winch = signal.getsignal(signal.SIGWINCH)

    def _on_winch(_signum: int, _frame: Any) -> None:
        _sync_winsize(stdin_fd, master_fd)

    signal.signal(signal.SIGWINCH, _on_winch)

    is_linux = detect_platform(instance) != "Windows"
    phase = "wait_banner" if is_linux else "passthrough"
    buf = b""
    phase_deadline = time.time() + 15.0
    keepalive_interval = max(10, int(shell_cfg.get("keepalive_seconds", 60)))
    init_payload = build_linux_keepalive_init(
        keepalive_seconds=keepalive_interval,
        auto_sudo=bool(shell_cfg.get("auto_sudo", False)),
    ).encode("utf-8")
    ready_sentinel = b"__SSM_READY_OK__"
    last_client_activity = time.time()

    try:
        tty.setraw(stdin_fd)
        while True:
            timeout = 0.1 if phase != "passthrough" else min(5.0, float(keepalive_interval))
            try:
                rlist, _, _ = select.select([stdin_fd, master_fd], [], [], timeout)
            except InterruptedError:
                continue

            now = time.time()

            if phase in ("wait_banner", "wait_prompt") and now >= phase_deadline:
                if buf:
                    os.write(stdout_fd, crlf(buf))
                    buf = b""
                phase = "passthrough"
            elif phase == "wait_ready" and now >= phase_deadline:
                buf = b""
                phase = "passthrough"

            if stdin_fd in rlist:
                try:
                    user_data = os.read(stdin_fd, 4096)
                except OSError:
                    break
                if not user_data:
                    break
                if phase in ("wait_banner", "wait_prompt") and buf:
                    os.write(stdout_fd, crlf(buf))
                    buf = b""
                    phase = "passthrough"
                ensure_pty_raw(master_fd, slave_name)
                os.write(master_fd, user_data)
                last_client_activity = now

            if master_fd in rlist:
                try:
                    chunk = os.read(master_fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break

                if phase == "passthrough":
                    os.write(stdout_fd, chunk)
                else:
                    buf += chunk
                    if phase == "wait_banner":
                        marker = b"Starting session with SessionId:"
                        if marker in buf:
                            nl = buf.find(b"\n", buf.index(marker))
                            if nl != -1:
                                os.write(stdout_fd, crlf(buf[: nl + 1]))
                                buf = buf[nl + 1 :]
                                phase = "wait_prompt"
                                phase_deadline = now + 4.0
                        elif len(buf) > 2048:
                            os.write(stdout_fd, crlf(buf))
                            buf = b""
                            phase = "passthrough"

                    if phase == "wait_prompt":
                        if b"$ " in buf or b"# " in buf:
                            last_nl = max(buf.rfind(b"\r\n"), buf.rfind(b"\n"))
                            if last_nl != -1:
                                os.write(stdout_fd, crlf(buf[: last_nl + 1]))
                            buf = b""
                            os.write(master_fd, init_payload)
                            phase = "wait_ready"
                            phase_deadline = now + 3.0

                    if phase == "wait_ready":
                        if ready_sentinel in buf:
                            after = buf.split(ready_sentinel, 1)[1].lstrip(b"\r\n")
                            if after:
                                os.write(stdout_fd, b"\r" + after)
                            buf = b""
                            phase = "passthrough"

            if proc.poll() is not None and not rlist:
                break

            if phase == "passthrough" and (now - last_client_activity) >= keepalive_interval:
                _pulse_keepalive_winsize(stdin_fd, master_fd)
                last_client_activity = now
    finally:
        if buf:
            try:
                os.write(stdout_fd, buf)
            except OSError:
                pass
        try:
            termios.tcsetattr(stdin_fd, termios.TCSAFLUSH, old_tty)
        except Exception:
            pass
        signal.signal(signal.SIGWINCH, prev_winch)
        try:
            os.close(master_fd)
        except OSError:
            pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


def connect_to_instance(
    profile: str,
    region: str,
    instance: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> None:
    """Open an interactive SSM shell session to ``instance``."""
    plat = platform_icon(instance)
    shell_cfg = load_shell_config(config)
    use_keepalive = (
        HAS_PTY
        and shell_cfg.get("keepalive", True)
        and platform.system() != "Windows"
        and detect_platform(instance) != "Windows"
        and sys.stdin.isatty()
        and sys.stdout.isatty()
    )
    ka_badge = " [dim](keepalive + anti-TMOUT active)[/]" if use_keepalive else ""
    console.print(f"\n[cyan]🔌 Connecting to {plat} {instance['name']} ({instance['id']}) via SSM…[/]{ka_badge}")

    try:
        cmd, session_id, ssm_client = start_ssm_session_cmd(profile, region, instance["id"])
    except Exception as exc:
        console.print(f"[red]✗ Failed to start SSM session: {exc}[/]")
        return

    log_connection(profile, region, instance, "shell")
    save_history(profile, region, instance)

    start_time = time.time()
    try:
        with ignore_session_signals():
            if use_keepalive:
                run_ssm_shell_with_keepalive(cmd, instance, shell_cfg)
            else:
                subprocess.run(cmd)
    except KeyboardInterrupt:
        pass
    finally:
        terminate_ssm_session(ssm_client, session_id)
    duration = time.time() - start_time

    log_connection(profile, region, instance, "shell", duration_seconds=duration)
    console.print(f"\n[dim]Session closed. Duration: {int(duration)}s[/]")
