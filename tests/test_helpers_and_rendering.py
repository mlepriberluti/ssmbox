"""Unit tests for formatting, platform detection, tables, cards, and SG rendering in helpers.py."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from os import terminal_size

from rich.console import Console

from ssmbox import helpers, params, sessions


def test_format_size_and_relative_time():
    assert helpers.format_size(512) == "512 B"
    assert helpers.format_size(2048) == "2.0 KB"
    assert helpers.format_size(5 * 1024 * 1024) == "5.0 MB"

    assert helpers.format_relative_time("") == ""
    assert helpers.format_relative_time("not-a-date") == ""
    assert helpers.format_relative_time((datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()) == "future"
    assert helpers.format_relative_time((datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()) == "just now"
    assert helpers.format_relative_time((datetime.now(timezone.utc) - timedelta(minutes=12)).isoformat()) == "12m ago"
    assert helpers.format_relative_time((datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()) == "5h ago"
    assert helpers.format_relative_time((datetime.now(timezone.utc) - timedelta(days=10)).isoformat()) == "10d ago"
    assert helpers.format_relative_time("2020-01-15T00:00:00+00:00") == "2020-01-15"


def test_detect_platform_and_env_from_tags_and_names():
    assert helpers.detect_platform({"tags": {"OsFamily": "Windows Server"}}) == "Windows"
    assert helpers.detect_platform({"tags": {"osSubFamily": "Linux"}}) == "Linux"
    assert helpers.detect_platform({"name": "prod-mssql-01"}) == "Windows"
    assert helpers.detect_platform({"name": "ubuntu-web-01"}) == "Linux"
    assert helpers.detect_platform({"name": "mystery-box"}) == ""
    assert helpers.platform_icon({"name": "mystery-box"}) == "\U0001f4bb"
    assert helpers.state_emoji("running") == "🟢"
    assert helpers.state_emoji("stopped") == "🔴"
    assert helpers.state_emoji("pending") == "🟡"
    assert helpers.get_env_tag({"name": "api-staging"}) == "staging"
    assert helpers.get_env_tag({"name": "plain-host"}) == ""


def test_wide_instance_table_tags_sg_params_and_sessions_rendering(monkeypatch, instance):
    monkeypatch.setattr(helpers.shutil, "get_terminal_size", lambda: terminal_size((180, 40)))
    insts = [
        {
            **instance("prod-web-01", "i-1", "10.0.0.1", platform="Linux"),
            "profile": "prod",
            "region": "us-east-1",
            "instance_type": "m6i.large",
            "launch_time": "2026-12-01T00:00:00+00:00",
            "ssm_ping": "Online",
            "agent_version": "3.3.1230.0",
            "az_name": "us-east-1a",
            "az_id": "use1-az1",
            "tags": {"Name": "prod-web-01", "Environment": "prod"},
        },
        {
            **instance("stg-win-01", "i-2", "10.0.0.2", platform="Windows", state="stopped"),
            "profile": "staging",
            "region": "eu-west-1",
            "ssm_ping": "Offline",
            "tags": {"Name": "stg-win-01", "Environment": "staging"},
        },
    ]

    buf = io.StringIO()
    con = Console(file=buf, width=180, force_terminal=False)
    con.print(helpers.instance_table(insts, show_account=True))
    out = buf.getvalue()
    assert "prod-web-01" in out
    assert "3.3.1230.0" in out
    assert "use1-az1" in out

    helpers.display_instance_tags(insts[0], {"Environment": "prod", "Owner": "platform"})
    helpers.display_instance_card(insts[0])
    helpers.display_instance_card(insts[1])
    helpers.display_security_groups([
        {
            "id": "sg-0123456789abcdef0",
            "name": "web-sg",
            "vpc_id": "vpc-12345",
            "description": "Web tier",
            "ingress": [
                {"proto": "tcp", "ports": "443", "source_dest": "0.0.0.0/0", "resolved": "", "description": "HTTPS"}
            ],
            "egress": [
                {"proto": "all", "ports": "all", "source_dest": "0.0.0.0/0", "resolved": "", "description": ""}
            ],
        }
    ])
    helpers.display_security_groups([])

    p = params.Parameter(name="/app/key", param_type="SecureString", value="secret", version=2, arn="arn:...", last_modified="2026-12-30 12:00:00")
    con.print(params.parameters_table([p]))
    params.display_parameter_panel(p)

    sess = sessions.ActiveSession(
        session_id="sess-1", target="i-1", target_name="prod-web-01",
        profile="prod", region="us-east-1", status="Active",
        owner="arn:aws:sts::111111111111:assumed-role/Admin/alice",
        document_name="Standard_Stream", start_date="2026-12-30T10:00:00+00:00",
    )
    con.print(sessions.sessions_table([sess]))
