"""Tests for redacted AWS debug logging, SSM AgentVersion, direct plugin invocation, and signal hygiene."""

from __future__ import annotations

import io
import json
import platform
import signal
from types import SimpleNamespace

from ssmbox import aws, debug, shell


def test_redact_headers_and_text():
    headers = {
        "Authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../sig",
        "X-Amz-Security-Token": "IQoJb3JpZ2luX2VjE...",
        b"Cookie": b"session=secret",
        "Content-Type": "application/x-amz-json-1.1",
        b"X-Amz-Target": b"AmazonSSM.StartSession",
    }
    redacted = debug.redact_headers(headers)
    assert redacted["Authorization"] == "[REDACTED]"
    assert redacted["X-Amz-Security-Token"] == "[REDACTED]"
    assert redacted["Cookie"] == "[REDACTED]"
    assert redacted["Content-Type"] == "application/x-amz-json-1.1"
    assert redacted["X-Amz-Target"] == "AmazonSSM.StartSession"

    raw = "GET / HTTP/1.1\nAuthorization: AWS4 secret\nHost: ssm.us-east-1.amazonaws.com\nX-Amz-Security-Token: tok123\n"
    cleaned = debug.redact_text(raw)
    assert "secret" not in cleaned
    assert "tok123" not in cleaned
    assert "Authorization: [REDACTED]" in cleaned
    assert "X-Amz-Security-Token: [REDACTED]" in cleaned


def test_attach_debug_hooks_logs_redacted_request_and_response():
    class FakeEvents:
        def __init__(self):
            self.handlers = {}

        def register(self, event_name, fn):
            self.handlers[event_name] = fn

    sess = SimpleNamespace(events=FakeEvents())
    buf = io.StringIO()
    debug.attach_debug_hooks(sess, stream=buf, force=True)
    debug.attach_debug_hooks(sess, stream=buf, force=True)

    req = SimpleNamespace(
        method="POST",
        url="https://ssm.us-east-1.amazonaws.com/",
        headers={"Authorization": "AWS4 secret", "X-Amz-Security-Token": "tok", "Host": "ssm.us-east-1.amazonaws.com"},
    )
    assert sess.events.handlers["before-send.*"](request=req) is None
    sess.events.handlers["after-call.*"](
        http_response=SimpleNamespace(status_code=200),
        model=SimpleNamespace(name="StartSession"),
    )

    out = buf.getvalue()
    assert "POST https://ssm.us-east-1.amazonaws.com/" in out
    assert "Authorization: [REDACTED]" in out
    assert "X-Amz-Security-Token: [REDACTED]" in out
    assert "secret" not in out
    assert "<-- 200 StartSession" in out


def test_get_ssm_info_captures_agent_version_platform_and_ping():
    class FakePaginator:
        def paginate(self, Filters):
            return [{
                "InstanceInformationList": [
                    {"InstanceId": "i-1", "PingStatus": "Online", "PlatformType": "Linux", "AgentVersion": "3.3.1230.0"},
                    {"InstanceId": "i-2", "PingStatus": "ConnectionLost", "PlatformType": "Windows", "AgentVersion": "3.2.2086.0"},
                ]
            }]

    class FakeSSM:
        def get_paginator(self, name):
            assert name == "describe_instance_information"
            return FakePaginator()

    class FakeSess:
        def client(self, service, **_kw):
            return FakeSSM()

    info = aws.get_ssm_info(FakeSess(), "us-east-1", ["i-1", "i-2", "i-3"])
    assert info["i-1"] == {"ping": "Online", "platform": "Linux", "agent_version": "3.3.1230.0"}
    assert info["i-2"] == {"ping": "ConnectionLost", "platform": "Windows", "agent_version": "3.2.2086.0"}
    assert info["i-3"] == {"ping": "Unknown", "platform": "", "agent_version": ""}


def test_start_ssm_session_cmd_direct_and_fallback(monkeypatch):
    captured = {}

    class FakeSSM:
        meta = SimpleNamespace(endpoint_url="https://ssm.us-east-1.amazonaws.com")

        def start_session(self, **kwargs):
            captured["start_kwargs"] = kwargs
            return {
                "SessionId": "sess-abc-123",
                "StreamUrl": "wss://ssmmessages.us-east-1.amazonaws.com/v1/data-channel/sess-abc-123",
                "TokenValue": "tok-xyz",
            }

        def terminate_session(self, SessionId):
            captured["terminated"] = SessionId

    class FakeSess:
        def client(self, service, **_kw):
            return FakeSSM()

    monkeypatch.setattr(
        shell.shutil, "which", lambda name: "/usr/local/bin/session-manager-plugin" if name == "session-manager-plugin" else None
    )

    cmd, sid, ssm_client = shell.start_ssm_session_cmd(
        "dev",
        "us-east-1",
        "i-0123456789abcdef0",
        document_name="AWS-StartPortForwardingSessionToRemoteHost",
        parameters={"host": ["rds.internal"], "portNumber": ["5432"], "localPortNumber": ["15432"]},
        session=FakeSess(),
    )
    assert sid == "sess-abc-123"
    assert cmd[0] == "/usr/local/bin/session-manager-plugin"
    assert json.loads(cmd[1])["SessionId"] == "sess-abc-123"
    assert cmd[4] == "dev"
    shell.terminate_ssm_session(ssm_client, sid)
    assert captured["terminated"] == "sess-abc-123"

    monkeypatch.setattr(shell.shutil, "which", lambda name: None)
    monkeypatch.setattr(shell, "find_aws_cli_v2", lambda: "/opt/homebrew/bin/aws")
    cmd2, sid2, client2 = shell.start_ssm_session_cmd("dev", "us-east-1", "i-123", session="mock")
    assert sid2 is None and client2 is None
    assert cmd2[:5] == ["/opt/homebrew/bin/aws", "ssm", "start-session", "--target", "i-123"]


def test_ignore_session_signals_ignores_and_restores():
    prev_int = signal.getsignal(signal.SIGINT)
    prev_quit = signal.getsignal(signal.SIGQUIT) if hasattr(signal, "SIGQUIT") else None
    prev_tstp = signal.getsignal(signal.SIGTSTP) if hasattr(signal, "SIGTSTP") else None

    with shell.ignore_session_signals():
        assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN
        if platform.system() != "Windows":
            if hasattr(signal, "SIGQUIT"):
                assert signal.getsignal(signal.SIGQUIT) == signal.SIG_IGN
            if hasattr(signal, "SIGTSTP"):
                assert signal.getsignal(signal.SIGTSTP) == signal.SIG_IGN

    assert signal.getsignal(signal.SIGINT) == prev_int
    if prev_quit is not None:
        assert signal.getsignal(signal.SIGQUIT) == prev_quit
    if prev_tstp is not None:
        assert signal.getsignal(signal.SIGTSTP) == prev_tstp
