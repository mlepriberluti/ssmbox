"""Tests for hardened single- and multi-instance SSM Run Command execution."""

from __future__ import annotations

import pytest

from ssmbox import commands


def test_parse_duration_seconds():
    assert commands.parse_duration_seconds("120") == 120
    assert commands.parse_duration_seconds("5m") == 300
    assert commands.parse_duration_seconds("1h30m") == 5400
    assert commands.parse_duration_seconds("2m15s") == 135
    assert commands.parse_duration_seconds(45) == 45
    assert commands.parse_duration_seconds("") == commands.DEFAULT_COMMAND_TIMEOUT
    for bad in ("0", "-5", "abc", "5x"):
        with pytest.raises(ValueError):
            commands.parse_duration_seconds(bad)


def test_execute_command_single_sets_execution_timeout_and_detects_truncation(instance):
    sent = {}

    class FakeSSM:
        def send_command(self, **kwargs):
            sent.update(kwargs)
            return {"Command": {"CommandId": "cmd-1"}}

        def get_command_invocation(self, CommandId, InstanceId):
            return {
                "Status": "Success",
                "ResponseCode": 0,
                "StandardOutputContent": "x" * commands.MAX_INLINE_OUTPUT_CHARS,
                "StandardErrorContent": "",
            }

    class FakeSess:
        def client(self, svc, **_kw):
            return FakeSSM()

    srv = instance("web-1", "i-1", platform="Linux")
    res = commands.execute_command_single(
        FakeSess(), "us-east-1", srv, "cat /var/log/huge.log", profile="dev", timeout=90, poll_interval=0.01
    )
    assert sent["DocumentName"] == "AWS-RunShellScript"
    assert sent["Parameters"]["executionTimeout"] == ["90"]
    assert sent["TimeoutSeconds"] == 90
    assert res.ok is True
    assert res.truncated is True
    assert res.to_dict()["truncated"] is True


def test_execute_command_single_uses_powershell_on_windows_and_propagates_exit_code(instance):
    sent = {}

    class FakeSSM:
        def send_command(self, **kwargs):
            sent.update(kwargs)
            return {"Command": {"CommandId": "cmd-win"}}

        def get_command_invocation(self, CommandId, InstanceId):
            return {
                "Status": "Failed",
                "StatusDetails": "Failed",
                "ResponseCode": 42,
                "StandardOutputContent": "",
                "StandardErrorContent": "boom\n",
            }

    class FakeSess:
        def client(self, svc, **_kw):
            return FakeSSM()

    srv = instance("win-1", "i-win", platform="Windows")
    res = commands.execute_command_single(
        FakeSess(), "us-east-1", srv, "exit 42", profile="dev", timeout=30, poll_interval=0.01
    )
    assert sent["DocumentName"] == "AWS-RunPowerShellScript"
    assert res.ok is False
    assert res.exit_code == 42
    assert res.error == ""
    assert res.stderr == "boom\n"


def test_wait_for_invocations_cancels_on_timeout():
    cancelled = []

    class FakeSSM:
        def get_command_invocation(self, CommandId, InstanceId):
            return {"Status": "InProgress", "StandardOutputContent": "partial"}

        def cancel_command(self, CommandId, InstanceIds):
            cancelled.append((CommandId, InstanceIds))

    out = commands.wait_for_invocations(
        FakeSSM(), "cmd-slow", ["i-1", "i-2"], timeout=0.05, poll_interval=0.01, cancel_on_timeout=True
    )
    assert cancelled == [("cmd-slow", ["i-1", "i-2"])]
    assert out["i-1"]["Status"] == "TimedOut"
    assert out["i-2"]["Status"] == "TimedOut"


def test_format_status_error_messages():
    assert "SSM agent running" in commands.format_status_error("i-1", "Undeliverable")
    assert "timed out" in commands.format_status_error("i-1", "ExecutionTimedOut", "ExecutionTimedOut")
    assert "cancelled" in commands.format_status_error("i-1", "Cancelled")
    assert "terminated" in commands.format_status_error("i-1", "Terminated")


def test_execute_command_batch_skips_offline_supports_per_os_callable_and_preserves_order(
    instance, monkeypatch
):
    monkeypatch.setattr(commands, "log_connection", lambda *a, **kw: None)
    sent_batches = []

    class FakeSSM:
        def send_command(self, InstanceIds, DocumentName, Parameters, TimeoutSeconds):
            sent_batches.append((tuple(InstanceIds), DocumentName, Parameters["commands"][0]))
            return {"Command": {"CommandId": f"cmd-{len(sent_batches)}"}}

        def get_command_invocation(self, CommandId, InstanceId):
            return {
                "Status": "Success",
                "ResponseCode": 0,
                "StandardOutputContent": f"ok:{InstanceId}\n",
                "StandardErrorContent": "",
            }

    class FakeSess:
        def client(self, svc, **_kw):
            return FakeSSM()

    insts = [
        {**instance("app-1", "i-1", platform="Linux"), "profile": "p1", "region": "us-east-1"},
        {**instance("app-offline", "i-2", platform="Linux"), "profile": "p1", "region": "us-east-1"},
        {**instance("win-1", "i-3", platform="Windows"), "profile": "p2", "region": "eu-west-1"},
    ]

    def fake_ssm_info(sess, region, ids):
        return {
            iid: {"ping": "Offline" if iid == "i-2" else "Online", "platform": "", "agent_version": "3.3"}
            for iid in ids
        }

    skipped_events = []
    done_events = []
    results, skipped = commands.execute_command_batch(
        {},
        insts,
        lambda is_win: "Get-Date" if is_win else "date",
        timeout=30,
        concurrency=0,
        skip_offline=True,
        on_done=done_events.append,
        on_skipped=lambda inst, ping: skipped_events.append((inst["id"], ping)),
        poll_interval=0.01,
        session_provider=lambda p, r: FakeSess(),
        ssm_info_provider=fake_ssm_info,
    )

    assert all("i-2" not in batch_ids for batch_ids, _, _ in sent_batches)
    by_doc = {doc: cmd for _, doc, cmd in sent_batches}
    assert by_doc["AWS-RunShellScript"] == "date"
    assert by_doc["AWS-RunPowerShellScript"] == "Get-Date"
    assert skipped_events == [("i-2", "Offline")]
    assert len(skipped) == 1
    assert [r.instance_id for r in results] == ["i-1", "i-3"]
    assert all(r.ok for r in results)
    assert len(done_events) == 2
