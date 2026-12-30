"""CLI contract tests covering subcommands, legacy flag aliases, completion, and pipe hygiene."""

from __future__ import annotations

import json

import pytest

from ssmbox import cli, commands, completion, params, paths, transfer
from ssmbox import config as cfg_mod
from ssmbox.sessions import ActiveSession


def test_split_passthrough_args_and_build_remote_command():
    cli_args, rest = cli.split_passthrough_args(["run", "web-1", "--", "df", "-h", "/"])
    assert cli_args == ["run", "web-1"]
    assert rest == ["df", "-h", "/"]
    assert cli.build_remote_command(rest) == "df -h /"

    assert cli.build_remote_command(["ps aux | grep nginx"]) == "ps aux | grep nginx"
    assert cli.build_remote_command(["grep", "hello world", "/tmp/a"]) == "grep 'hello world' /tmp/a"
    assert cli.build_remote_command(["Write-Host", "hello world"], is_windows=True) == 'Write-Host "hello world"'


def test_normalize_legacy_argv():
    assert cli.normalize_legacy_argv(["--connect", "web-01"]) == ["connect", "web-01"]
    assert cli.normalize_legacy_argv(["--connect=web-01"]) == ["connect", "web-01"]
    assert cli.normalize_legacy_argv(["-p", "dev", "--lookup", "web", "-o", "json"]) == [
        "-p", "dev", "lookup", "web", "-o", "json"
    ]
    assert cli.normalize_legacy_argv(["--refresh-cache"]) == ["cache", "refresh"]
    assert cli.normalize_legacy_argv(["--export-excel"]) == ["export", "--format", "xlsx"]
    assert cli.normalize_legacy_argv(["--terminate-session", "s-1"]) == ["sessions", "terminate", "s-1"]
    assert cli.normalize_legacy_argv(["--grid", "web-01", "--grid-count", "4"]) == [
        "grid", "web-01", "--count", "4"
    ]
    assert cli.normalize_legacy_argv(["--doctor", "-o", "json"]) == ["doctor", "-o", "json"]


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert "ssmbox" in capsys.readouterr().out


@pytest.mark.parametrize("shell_name", ["bash", "zsh", "fish", "powershell"])
def test_completion_scripts_generate_and_exit_zero(shell_name, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["completion", shell_name])
    assert exc.value.code == 0
    assert "--_complete" in capsys.readouterr().out


def test_dynamic_complete_candidates_reads_cache_config_and_presets(sample_cache):
    cfg_mod.add_port_preset("prod-rds", 5432, 5432, "rds.internal")
    assert completion.complete_candidates("servers", "worker") == ["dev-worker-01", "dev-worker-02"]
    assert completion.complete_candidates("presets", "prod") == ["prod-rds"]

    cfg = {"profiles": ["dev", "staging"], "regions": ["us-east-1", "eu-west-1"]}
    assert completion.complete_candidates("profiles", "st", config=cfg) == ["staging"]
    assert completion.complete_candidates("regions", "eu-", config=cfg) == ["eu-west-1"]
    assert "--forward" in completion.complete_candidates("flags", "--f", config=cfg)


def test_cli_internal_complete_handles_dash_prefixes(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--_complete", "flags", "--f"])
    assert exc.value.code == 0
    lines = capsys.readouterr().out.splitlines()
    assert "--fav" in lines
    assert "--forward" in lines


def test_cli_lookup_subcommand_and_legacy_alias_json(sample_cache, capsys):
    for argv in (
        ["lookup", "web", "--profile", "staging", "--output", "json"],
        ["-p", "staging", "lookup", "web", "-o", "json"],
        ["--lookup", "web", "--profile", "staging", "--output", "json"],
    ):
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert exc.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert len(data) == 1
        assert data[0]["id"] == "i-0000000000000005"


def test_cli_run_single_and_multi(sample_cache, monkeypatch, capsys):
    monkeypatch.setattr(cli, "validate_credentials", lambda p, r, **kw: "fake-sess")
    monkeypatch.setattr(cli, "log_connection", lambda *a, **kw: None)
    monkeypatch.setattr(
        cli,
        "execute_command_single",
        lambda sess, region, inst, cmd_str, **kw: commands.CommandResult(
            instance_id=inst["id"], name=inst["name"], profile=inst["profile"], region=region,
            status="Failed", exit_code=7, stdout="", stderr="err\n",
        ),
    )

    with pytest.raises(SystemExit) as exc:
        cli.main(["run", "api", "-o", "json", "--", "false"])
    assert exc.value.code == 7
    payload = json.loads(capsys.readouterr().out)
    assert payload["exit_code"] == 7
    assert payload["instance_id"] == "i-0000000000000002"

    def fake_batch(cfg, instances, cmd_str, on_done=None, **kw):
        results = [
            commands.CommandResult(
                instance_id=i["id"], name=i["name"], profile=i["profile"], region=i["region"],
                status="Success", exit_code=0, stdout=f"up on {i['name']}\n",
            )
            for i in instances
        ]
        if on_done:
            for r in results:
                on_done(r)
        return results, []

    monkeypatch.setattr(cli, "execute_command_batch", fake_batch)
    with pytest.raises(SystemExit) as exc2:
        cli.main(["--run", "worker", "--", "uptime"])
    assert exc2.value.code == 0
    out = capsys.readouterr().out
    assert "[dev-worker-01] up on dev-worker-01" in out
    assert "[dev-worker-02] up on dev-worker-02" in out


def test_cli_forward_subcommand_and_preset(sample_cache, monkeypatch):
    monkeypatch.setattr(cli, "check_ssm_plugin", lambda url: None)
    monkeypatch.setattr(cli, "validate_credentials", lambda p, r: "fake-sess")
    monkeypatch.setattr(cli, "is_local_port_in_use", lambda port: (False, ""))
    calls = []
    monkeypatch.setattr(
        cli,
        "forward_port",
        lambda profile, region, inst, lp, rp, remote_host=None, check_port=True: (
            calls.append((inst["id"], lp, rp, remote_host)) or True
        ),
    )

    with pytest.raises(SystemExit) as exc:
        cli.main(["forward", "api", "--local", "15432", "--remote", "rds.internal:5432"])
    assert exc.value.code == 0
    assert calls[-1] == ("i-0000000000000002", 15432, 5432, "rds.internal")

    cfg_mod.add_port_preset("my-db", 3306, 3306, "mysql.internal")
    with pytest.raises(SystemExit) as exc2:
        cli.main(["--forward", "api", "--preset", "my-db"])
    assert exc2.value.code == 0
    assert calls[-1] == ("i-0000000000000002", 3306, 3306, "mysql.internal")


def test_cli_cp_inband_upload_json(sample_cache, tmp_path, monkeypatch, capsys):
    f = tmp_path / "hello.txt"
    f.write_text("hi", encoding="utf-8")
    monkeypatch.setattr(cli, "validate_credentials", lambda p, r, **kw: "fake-sess")
    monkeypatch.setattr(
        cli,
        "inband_upload",
        lambda sess, region, inst, local, remote, **kw: transfer.TransferResult(
            direction="upload", source=local, destination=f"{inst['id']}:{remote}",
            bytes=2, via="inband", chunks=1,
        ),
    )

    with pytest.raises(SystemExit) as exc:
        cli.main(["cp", str(f), "api:/tmp/hello.txt", "--via", "inband", "-o", "json"])
    assert exc.value.code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["via"] == "inband"
    assert data["bytes"] == 2
    assert data["destination"] == "i-0000000000000002:/tmp/hello.txt"


def test_cli_param_get_prints_raw_value_only_on_stdout(monkeypatch, capsys):
    def fake_val(p, r, **kw):
        cli.console.print("[green]✓ Authenticated as: arn:aws:sts::111111111111[/]")
        return "fake-sess"

    monkeypatch.setattr(cli, "validate_credentials", fake_val)
    monkeypatch.setattr(
        cli,
        "get_parameter",
        lambda sess, region, name: params.Parameter(
            name=name, param_type="SecureString", value="top-secret-pw", version=4
        ),
    )

    with pytest.raises(SystemExit) as exc:
        cli.main(["param", "get", "/app/prod/DB_PASS"])
    assert exc.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == "top-secret-pw\n"
    assert "Authenticated" in captured.err


def test_cli_sessions_init_cache_export_doctor(sample_cache, tmp_path, monkeypatch, capsys):
    # init non-interactive
    with pytest.raises(SystemExit) as exc:
        cli.main(["init", "--profiles", "dev,staging", "--regions", "us-east-1,eu-west-1"])
    assert exc.value.code == 0
    assert paths.config_file().exists()
    capsys.readouterr()  # flush init banner before testing JSON stdout

    # cache status json
    with pytest.raises(SystemExit) as exc2:
        cli.main(["cache", "status", "-o", "json"])
    assert exc2.value.code == 0
    status = json.loads(capsys.readouterr().out)
    assert status["count"] == 5

    # export csv
    csv_file = tmp_path / "fleet.csv"
    with pytest.raises(SystemExit) as exc3:
        cli.main(["export", "--format", "csv", "--output-file", str(csv_file), "-o", "json"])
    assert exc3.value.code == 0
    assert json.loads(capsys.readouterr().out)["path"] == str(csv_file)

    # sessions & terminate
    monkeypatch.setattr(
        cli,
        "list_active_sessions",
        lambda cfg, **kw: ([
            ActiveSession(
                session_id="sess-1", target="i-1", target_name="dev-web-01",
                profile="dev", region="us-east-1", status="Active",
                owner="alice", document_name="Standard_Stream", start_date="2026-12-18T12:00:00+00:00",
            )
        ], []),
    )
    with pytest.raises(SystemExit) as exc4:
        cli.main(["sessions", "-o", "json"])
    assert exc4.value.code == 0
    assert json.loads(capsys.readouterr().out)[0]["session_id"] == "sess-1"

    monkeypatch.setattr(cli, "find_and_terminate_session", lambda cfg, sid, **kw: ("dev", "us-east-1", sid))
    with pytest.raises(SystemExit) as exc5:
        cli.main(["sessions", "terminate", "sess-1", "-o", "json"])
    assert exc5.value.code == 0
    assert json.loads(capsys.readouterr().out) == {"terminated": "sess-1", "profile": "dev", "region": "us-east-1"}

    # doctor json
    with pytest.raises(SystemExit) as exc6:
        cli.main(["doctor", "-o", "json"])
    assert exc6.value.code == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_non_interactive_bare_invocation_exits_cleanly_without_rebuilding_cache(monkeypatch, capsys):
    rebuilt = []
    monkeypatch.setattr(cli, "build_cache", lambda *a, **kw: rebuilt.append(True))
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)

    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2
    assert rebuilt == []
    assert "requires a TTY" in capsys.readouterr().err


def test_cli_state_favorite_preset_and_non_interactive(sample_cache, capsys):
    from ssmbox import aws

    # favorite add / list / remove
    with pytest.raises(SystemExit) as exc:
        cli.main(["favorite", "add", "i-0000000000000001", "-o", "json"])
    assert exc.value.code == 0
    assert json.loads(capsys.readouterr().out)["added"] == "i-0000000000000001"

    # preset add / list / remove
    with pytest.raises(SystemExit) as exc2:
        cli.main(["preset", "add", "dev-pg", "--local", "15432", "--remote", "db.internal:5432", "-o", "json"])
    assert exc2.value.code == 0
    assert json.loads(capsys.readouterr().out)["saved"] == "dev-pg"

    # state --include-instances -o json returns everything in one atomic payload
    with pytest.raises(SystemExit) as exc3:
        cli.main(["--non-interactive", "state", "--include-instances", "-o", "json"])
    assert exc3.value.code == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["cache"]["count"] == 5
    assert len(snap["instances"]) == 5
    assert len(snap["favorites"]) == 1
    assert len(snap["presets"]) == 1
    assert aws.is_non_interactive() is False  # cleaned up in finally

    with pytest.raises(SystemExit) as exc4:
        cli.main(["favorite", "remove", "i-0000000000000001", "-o", "json"])
    assert exc4.value.code == 0
    assert json.loads(capsys.readouterr().out)["removed"] == "i-0000000000000001"

    with pytest.raises(SystemExit) as exc5:
        cli.main(["preset", "remove", "dev-pg", "-o", "json"])
    assert exc5.value.code == 0
    assert json.loads(capsys.readouterr().out)["removed"] == "dev-pg"
