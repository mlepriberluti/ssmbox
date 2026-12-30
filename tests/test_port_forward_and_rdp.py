"""Tests for port forwarding specs and Quick RDP hardening/cleanup."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ssmbox import port_forward, rdp


@pytest.mark.parametrize(
    "spec,expected",
    [
        ("5432", ("", 5432)),
        ("rds.internal:5432", ("rds.internal", 5432)),
        ("10.0.1.5:3306", ("10.0.1.5", 3306)),
    ],
)
def test_parse_remote_forward_spec_valid(spec, expected):
    assert port_forward.parse_remote_forward_spec(spec) == expected


@pytest.mark.parametrize("bad", ["", "0", "65536", "abc", ":5432", "host:abc", "::1:5432"])
def test_parse_remote_forward_spec_invalid(bad):
    with pytest.raises(ValueError):
        port_forward.parse_remote_forward_spec(bad)


def test_forward_port_rejects_out_of_range_ports(instance):
    assert port_forward.forward_port("dev", "us-east-1", instance("w", "i-1"), 0, 80, check_port=False) is False
    assert port_forward.forward_port("dev", "us-east-1", instance("w", "i-1"), 8080, 70000, check_port=False) is False


def test_rdp_username_password_and_private_rdp_file():
    u1 = rdp.generate_rdp_username()
    u2 = rdp.generate_rdp_username()
    assert u1 != u2
    assert len(u1) <= 20
    assert u1.startswith("ssmbox-rdp-")

    pw = rdp.generate_rdp_password()
    assert len(pw) == 16
    assert any(c.islower() for c in pw)
    assert any(c.isupper() for c in pw)
    assert any(c.isdigit() for c in pw)

    rdp_path = rdp.write_private_rdp_file("i-0001", 13389, u1)
    assert rdp_path is not None
    try:
        p = Path(rdp_path)
        assert p.exists()
        text = p.read_text(encoding="utf-8")
        assert "localhost:13389" in text
        assert f"username:s:{u1}" in text
        if os.name != "nt":
            assert (p.stat().st_mode & 0o777) == 0o600
    finally:
        os.unlink(rdp_path)


def test_quick_rdp_cleans_up_temp_user_when_tunnel_fails(monkeypatch, instance):
    removed = []
    monkeypatch.setattr(rdp, "create_session", lambda **kw: "fake-sess")
    monkeypatch.setattr(rdp, "create_rdp_user", lambda *a, **kw: (True, "SSM_RDP_USER_CREATED", ""))
    monkeypatch.setattr(rdp, "find_available_rdp_port", lambda p=3389: 13389)
    monkeypatch.setattr(
        rdp, "start_ssm_session_cmd", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("tunnel err"))
    )
    monkeypatch.setattr(
        rdp, "remove_rdp_user", lambda s, r, iid, user: removed.append(user) or (True, "SSM_RDP_USER_REMOVED", "")
    )

    rdp.quick_rdp("dev", "us-east-1", instance("win-01", "i-win1", platform="Windows"))
    assert len(removed) == 1
    assert removed[0].startswith("ssmbox-rdp-")
