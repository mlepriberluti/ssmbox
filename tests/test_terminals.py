"""Tests for tiled terminal grid backends (iTerm2, tmux, Windows Terminal)."""

from __future__ import annotations

import shlex

import pytest

from ssmbox import terminals
from ssmbox.config import load_history
from ssmbox.terminals import (
    Pane,
    backend_order,
    build_iterm_script,
    build_tmux_commands,
    build_wt_args,
    column_layout,
    posix_command,
    session_argv,
)


def _panes(n: int, name: str = "srv") -> list[Pane]:
    return [
        Pane(
            f"{name}-{i}",
            session_argv(
                {"id": f"i-{i:017d}", "region": "us-east-1", "profile": "dev"},
                aws=r"C:\Program Files\Amazon\AWSCLIV2\aws.exe",
            ),
        )
        for i in range(n)
    ]


@pytest.mark.parametrize("n", range(1, 13))
def test_column_layout_is_balanced(n):
    rows = column_layout(n)
    assert sum(rows) == n
    assert max(rows) - min(rows) <= 1
    assert rows == sorted(rows, reverse=True)


def _wt_commands(args):
    cmds, cur = [], []
    for a in args[1:]:
        if a == ";":
            cmds.append(cur)
            cur = []
        else:
            cur.append(a)
    cmds.append(cur)
    return cmds


@pytest.mark.parametrize("n", range(1, 13))
def test_wt_args_create_one_pane_per_session_with_valid_sizes(n):
    panes = _panes(n)
    args = build_wt_args(panes, wt="wt.exe")
    cmds = _wt_commands(args)
    assert cmds[0][:3] == ["-w", "new", "new-tab"]
    created = [c for c in cmds if "new-tab" in c or (c and c[0] == "split-pane")]
    assert len(created) == n
    cols = len(column_layout(n))
    for c in cmds:
        if c and c[0] == "split-pane":
            assert 0 < float(c[c.index("--size") + 1]) < 1
        if c and c[0] == "focus-pane":
            assert 0 <= int(c[c.index("-t") + 1]) < cols


@pytest.mark.parametrize("n", [1, 2, 5, 12])
def test_iterm_script_writes_each_pane_in_isolated_window(n):
    script = build_iterm_script(_panes(n))
    assert script.count("write text") == n
    assert script.count("split vertically") == len(column_layout(n)) - 1
    assert "set myWin to (create window with default profile)" in script
    assert "create tab" not in script


def test_iterm_escapes_quotes_and_posix_quotes_names():
    script = build_iterm_script([Pane('evil"name\\x', ["aws", "ssm"])])
    assert 'set name to "evil\\"name\\\\x"' in script

    pane = Pane("it's a box", ["/usr/local/bin/aws", "ssm", "start-session", "--target", "i-1"])
    first, second = posix_command(pane).split("; ", 1)
    assert shlex.split(first) == ["echo", "Connecting to it's a box..."]
    assert shlex.split(second) == pane.argv


def test_tmux_commands_inside_and_outside():
    cmds = build_tmux_commands(_panes(3), "s1", sync=True, inside_tmux=True)
    assert cmds[-1] == ["tmux", "switch-client", "-t", "s1"]
    assert ["tmux", "set-window-option", "-t", "s1", "synchronize-panes", "on"] in cmds

    cmds2 = build_tmux_commands(_panes(2), "s1", sync=False, inside_tmux=False)
    assert cmds2[-1] == ["tmux", "attach-session", "-t", "s1"]
    assert not any("synchronize-panes" in c for c in cmds2)


def test_backend_order_and_multi_connect(monkeypatch, instance):
    assert backend_order("auto", "Darwin") == ["iterm", "tmux", "terminal_app"]
    assert backend_order("auto", "Windows") == ["wt", "windows_console"]
    assert backend_order("tmux", "Darwin") == ["tmux", "iterm", "terminal_app"]
    assert backend_order("bogus", "Linux") == ["tmux"]

    seen = {}
    monkeypatch.setattr(
        terminals, "BACKENDS", {name: lambda p, s: seen.update(panes=p, sync=s) or True for name in terminals.BACKENDS}
    )
    monkeypatch.setattr(terminals, "find_aws_cli_v2", lambda: "/usr/local/bin/aws")

    srv = {**instance("box", "i-1"), "profile": "p", "region": "r"}
    terminals.multi_connect([srv] * 3, config={})
    assert [p.title for p in seen["panes"]] == ["box [1/3]", "box [2/3]", "box [3/3]"]
    assert seen["sync"] is False
    assert len(load_history()) == 1

    servers = [{**instance(f"box{i}", f"i-{i}"), "profile": "p", "region": "r"} for i in range(3)]
    terminals.multi_connect(servers, config={"grid": {"sync_panes": "auto"}})
    assert seen["sync"] is True
