"""Open several SSM shell sessions at once, tiled in one terminal window.

Backends, tried in order (or forced via ``grid.terminal`` in ``config.yaml``):
  macOS   : iTerm2 split panes (new isolated window) -> tmux -> Terminal.app windows
  Windows : Windows Terminal split panes (wt.exe) -> separate console windows
  Linux   : tmux -> sequential fallback
"""

from __future__ import annotations

import math
import os
import platform
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ssmbox.aws import find_aws_cli_v2
from ssmbox.config import load_grid_config, log_connection, save_history
from ssmbox.constants import console

ITERM_PATHS = ("/Applications/iTerm.app", os.path.expanduser("~/Applications/iTerm.app"))


@dataclass
class Pane:
    title: str
    argv: list[str]


# ── Layout ────────────────────────────────────────────────────────────────────


def _calculate_grid(n: int) -> tuple[int, int]:
    cols = math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    return rows, cols


def column_layout(n: int) -> list[int]:
    """Rows per column, filled left to right, e.g. 5 -> ``[2, 2, 1]``; 7 -> ``[3, 2, 2]``."""
    if n <= 0:
        return []
    _, cols = _calculate_grid(n)
    rows: list[int] = []
    remaining = n
    for c in range(cols):
        r = math.ceil(remaining / (cols - c))
        rows.append(r)
        remaining -= r
    return rows


# ── Commands ──────────────────────────────────────────────────────────────────


def session_argv(inst: dict[str, Any], aws: str = "aws") -> list[str]:
    return [
        aws,
        "ssm",
        "start-session",
        "--target",
        inst["id"],
        "--region",
        inst["region"],
        "--profile",
        inst["profile"],
    ]


def posix_command(pane: Pane, hold_on_error: bool = False) -> str:
    """Build a POSIX shell line printing a banner then running the SSM session."""
    banner = f"Connecting to {pane.title}..."
    cmd = f"echo {shlex.quote(banner)}; {shlex.join(pane.argv)}"
    if hold_on_error:
        cmd += " || { echo; echo 'Session failed - press Enter to close'; read _; }"
    return cmd


def _applescript_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


# ── iTerm2 ────────────────────────────────────────────────────────────────────


def iterm_installed() -> bool:
    return any(os.path.exists(p) for p in ITERM_PATHS)


def build_iterm_script(panes: list[Pane]) -> str:
    rows_per_col = column_layout(len(panes))
    # Always open a NEW isolated window so broadcast input cannot leak to other tabs.
    lines = [
        'tell application "iTerm"',
        "    activate",
        "    set myWin to (create window with default profile)",
        "    set myTab to current tab of myWin",
        "    tell myTab",
        "        set colSessions to {current session}",
    ]
    for i in range(1, len(rows_per_col)):
        lines.append(
            f"        set end of colSessions to (split vertically with default profile) of item {i} of colSessions"
        )

    idx = 0
    for c, n_rows in enumerate(rows_per_col):
        lines.append(f"        set rowSessions to {{item {c + 1} of colSessions}}")
        for r in range(1, n_rows):
            lines.append(
                f"        set end of rowSessions to (split horizontally with default profile) of item {r} of rowSessions"
            )
        for r in range(n_rows):
            pane = panes[idx]
            lines.append(f"        tell item {r + 1} of rowSessions")
            lines.append(f"            set name to {_applescript_string(pane.title)}")
            lines.append(f"            write text {_applescript_string(posix_command(pane))}")
            lines.append("        end tell")
            idx += 1
    lines += ["    end tell", "end tell"]
    return "\n".join(lines)


def _open_iterm(panes: list[Pane], sync: bool) -> bool:
    try:
        subprocess.run(["osascript", "-e", build_iterm_script(panes)], check=True)
    except Exception as exc:
        console.print(f"[red]✗ iTerm2 AppleScript failed: {exc}[/]")
        return False
    console.print("[green]✓ Opened in a new iTerm2 window. Panes are independent — typing goes to one pane only.[/]")
    if sync:
        console.print(
            "[dim]  To type into every pane of this grid: Shell ▸ Broadcast Input ▸ "
            "Broadcast to all panes in current tab (affects this grid window only).[/]"
        )
    return True


# ── tmux ──────────────────────────────────────────────────────────────────────


def build_tmux_commands(
    panes: list[Pane],
    session_name: str,
    sync: bool,
    inside_tmux: bool,
) -> list[list[str]]:
    cmds: list[list[str]] = [
        ["tmux", "new-session", "-d", "-s", session_name, posix_command(panes[0], hold_on_error=True)]
    ]
    for pane in panes[1:]:
        cmds.append(["tmux", "split-window", "-t", session_name, posix_command(pane, hold_on_error=True)])
        cmds.append(["tmux", "select-layout", "-t", session_name, "tiled"])
    if sync:
        cmds.append(["tmux", "set-window-option", "-t", session_name, "synchronize-panes", "on"])
    cmds.append(["tmux", "switch-client" if inside_tmux else "attach-session", "-t", session_name])
    return cmds


def _open_tmux(panes: list[Pane], sync: bool) -> bool:
    if shutil.which("tmux") is None:
        return False
    session_name = f"ssmbox-grid-{int(time.time())}"
    cmds = build_tmux_commands(panes, session_name, sync, inside_tmux=bool(os.environ.get("TMUX")))
    try:
        subprocess.run(cmds[0], check=True)
    except Exception as exc:
        console.print(f"[red]✗ tmux grid failed: {exc}[/]")
        return False
    if sync:
        console.print("[green]✓ Opening in tmux. Panes are SYNCHRONIZED — keystrokes go to every server.[/]")
    else:
        console.print(
            "[green]✓ Opening in tmux. Panes are independent "
            "(Ctrl-b :setw synchronize-panes on to sync).[/]"
        )
    for cmd in cmds[1:]:
        try:
            subprocess.run(cmd, check=True)
        except Exception as exc:
            console.print(f"[yellow]⚠ tmux: {' '.join(cmd[:2])} failed: {exc}[/]")
    return True


# ── Windows Terminal ──────────────────────────────────────────────────────────


def build_wt_args(panes: list[Pane], wt: str = "wt") -> list[str]:
    """Build ``wt.exe`` arguments for a balanced tiled grid in a new window."""
    rows_per_col = column_layout(len(panes))
    cols = len(rows_per_col)
    starts = [sum(rows_per_col[:c]) for c in range(cols)]

    def _pane_args(i: int) -> list[str]:
        pane = panes[i]
        return ["--title", pane.title, "--suppressApplicationTitle", "--", *pane.argv]

    args = [wt, "-w", "new", "new-tab", *_pane_args(starts[0])]
    for c in range(1, cols):
        size = (cols - c) / (cols - c + 1)
        args += [";", "split-pane", "-V", "--size", f"{size:.4f}", *_pane_args(starts[c])]
    for c, n_rows in enumerate(rows_per_col):
        if n_rows == 1:
            continue
        args += [";", "focus-pane", "-t", str(c)]
        for r in range(1, n_rows):
            size = (n_rows - r) / (n_rows - r + 1)
            args += [";", "split-pane", "-H", "--size", f"{size:.4f}", *_pane_args(starts[c] + r)]
    return args


def _open_windows_terminal(panes: list[Pane], sync: bool) -> bool:
    wt = shutil.which("wt")
    if not wt:
        return False
    try:
        subprocess.Popen(build_wt_args(panes, wt=wt))
    except Exception as exc:
        console.print(f"[red]✗ Windows Terminal failed: {exc}[/]")
        return False
    if sync:
        console.print("[green]✓ Opened in a new Windows Terminal window. Panes are independent.[/]")
        console.print(
            "[dim]  To type into every pane of this grid: Ctrl+Shift+P → "
            "'Toggle broadcast input to all panes' (affects this grid window only).[/]"
        )
    else:
        console.print("[green]✓ Opened in Windows Terminal.[/]")
    return True


def _open_windows_consoles(panes: list[Pane], _sync: bool) -> bool:
    if platform.system() != "Windows":
        return False
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    for pane in panes:
        subprocess.Popen(["cmd", "/k", *pane.argv], creationflags=flags)
    console.print(f"[green]✓ Opened {len(panes)} console window(s). Install Windows Terminal for a tiled grid.[/]")
    return True


# ── Terminal.app ──────────────────────────────────────────────────────────────


def _open_terminal_app(panes: list[Pane], _sync: bool) -> bool:
    if platform.system() != "Darwin":
        return False
    for pane in panes:
        script = f'tell application "Terminal" to do script {_applescript_string(posix_command(pane))}'
        subprocess.run(["osascript", "-e", script])
    console.print(f"[green]✓ Opened {len(panes)} Terminal.app window(s).[/]")
    return True


BACKENDS: dict[str, Callable[[list[Pane], bool], bool]] = {
    "iterm": lambda panes, sync: iterm_installed() and _open_iterm(panes, sync),
    "tmux": _open_tmux,
    "terminal_app": _open_terminal_app,
    "wt": _open_windows_terminal,
    "windows_console": _open_windows_consoles,
}


def backend_order(preferred: str = "auto", system: str | None = None) -> list[str]:
    plat = system or platform.system()
    if plat == "Darwin":
        order = ["iterm", "tmux", "terminal_app"]
    elif plat == "Windows":
        order = ["wt", "windows_console"]
    else:
        order = ["tmux"]
    if preferred and preferred != "auto" and preferred in BACKENDS:
        order = [preferred, *[b for b in order if b != preferred]]
    return order


# ── Entry point ───────────────────────────────────────────────────────────────


def multi_connect(
    instances: list[dict[str, Any]],
    config: dict[str, Any] | None = None,
    sync_panes: bool | None = None,
) -> None:
    """Open one terminal pane per entry in ``instances``."""
    if not instances:
        return
    gcfg = load_grid_config(config or {})
    unique_ids = {inst.get("id") for inst in instances if inst.get("id")}
    is_single_server = len(unique_ids) == 1

    if sync_panes is None:
        setting = gcfg.get("sync_panes", "auto")
        sync_panes = (not is_single_server) if setting in (None, "auto") else bool(setting)

    aws_bin = find_aws_cli_v2() or "aws"
    panes = []
    for idx, inst in enumerate(instances, 1):
        title = str(inst.get("name") or inst["id"])
        if is_single_server and len(instances) > 1:
            title = f"{title} [{idx}/{len(instances)}]"
        panes.append(Pane(title=title, argv=session_argv(inst, aws_bin)))

    if is_single_server:
        console.print(
            f"\n[cyan]🚀 Opening {len(instances)} terminal(s) to {instances[0].get('name', 'N/A')}…[/]"
        )
    else:
        console.print(f"\n[cyan]🚀 Opening a grid of {len(instances)} server(s)…[/]")

    logged: set[str] = set()
    for inst in instances:
        log_connection(
            inst["profile"],
            inst["region"],
            inst,
            "grid-shell" if is_single_server else "multi-shell",
        )
        if inst["id"] not in logged:
            save_history(inst["profile"], inst["region"], inst)
            logged.add(inst["id"])

    for name in backend_order(gcfg.get("terminal", "auto")):
        if BACKENDS[name](panes, sync_panes):
            return

    console.print("[yellow]⚠ No tiling terminal found (install tmux). Connecting one after another…[/]")
    from ssmbox.shell import connect_to_instance

    for inst in {i["id"]: i for i in instances}.values():
        connect_to_instance(inst["profile"], inst["region"], inst, config=config)
