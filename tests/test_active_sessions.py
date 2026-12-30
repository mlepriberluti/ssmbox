"""Tests for Active SSM Sessions listing and termination across profiles/regions."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ssmbox import sessions


def _make_session_factory(per_pr, terminated):
    def factory(profile_name=None, region_name=None):
        key = (profile_name, region_name)
        pages = per_pr.get(key, [])

        class FakeSSM:
            def describe_sessions(self, State, NextToken=None):
                assert State == "Active"
                if isinstance(pages, Exception):
                    raise pages
                idx = int(NextToken or 0)
                if idx >= len(pages):
                    return {"Sessions": []}
                resp = {"Sessions": pages[idx]}
                if idx + 1 < len(pages):
                    resp["NextToken"] = str(idx + 1)
                return resp

            def terminate_session(self, SessionId):
                terminated.append((profile_name, region_name, SessionId))
                return {"SessionId": SessionId}

        class FakeSess:
            def client(self, svc, **_kw):
                return FakeSSM()

        return FakeSess()

    return factory


def test_list_active_sessions_enriches_from_cache_paginates_and_sorts(sample_cache):
    terminated = []
    per_pr = {
        ("dev", "us-east-1"): [
            [{
                "SessionId": "sess-old",
                "Target": "i-0000000000000001",
                "Status": "Active",
                "Owner": "arn:aws:sts::111111111111:assumed-role/Admin/alice",
                "DocumentName": "SSM-SessionManagerRunShell",
                "StartDate": datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc),
            }],
            [{
                "SessionId": "sess-new",
                "Target": "i-0000000000000002",
                "Status": "Active",
                "Owner": "arn:aws:sts::111111111111:assumed-role/Admin/bob",
                "DocumentName": "AWS-StartPortForwardingSession",
                "StartDate": datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc),
            }],
        ],
        ("staging", "us-east-1"): RuntimeError("access denied"),
    }

    cfg = {"profiles": ["dev", "staging"], "regions": ["us-east-1"]}
    found, errors = sessions.list_active_sessions(
        cfg, show_status=False, session_factory=_make_session_factory(per_pr, terminated)
    )
    assert [s.session_id for s in found] == ["sess-new", "sess-old"]
    assert found[0].target_name == "dev-api-01"
    assert found[1].target_name == "dev-web-01"
    assert len(errors) == 1 and "staging/us-east-1" in errors[0]

    filtered, _ = sessions.list_active_sessions(
        cfg, target_filter="api", show_status=False,
        session_factory=_make_session_factory(per_pr, terminated),
    )
    assert [s.session_id for s in filtered] == ["sess-new"]


def test_find_and_terminate_session_auto_discovers_owner(sample_cache):
    terminated = []
    per_pr = {
        ("staging", "eu-west-1"): [[{
            "SessionId": "sess-target",
            "Target": "i-0000000000000005",
            "Status": "Active",
            "Owner": "alice",
            "StartDate": datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc),
        }]]
    }
    cfg = {"profiles": ["dev", "staging"], "regions": ["eu-west-1"]}
    factory = _make_session_factory(per_pr, terminated)

    profile, region, sid = sessions.find_and_terminate_session(cfg, "sess-target", session_factory=factory)
    assert (profile, region, sid) == ("staging", "eu-west-1", "sess-target")
    assert terminated == [("staging", "eu-west-1", "sess-target")]

    with pytest.raises(LookupError, match="not found"):
        sessions.find_and_terminate_session(cfg, "sess-missing", session_factory=factory)


def test_flow_active_sessions_scripted(monkeypatch):
    s1 = sessions.ActiveSession(
        session_id="sess-1", target="i-1", target_name="dev-web-01",
        profile="dev", region="us-east-1", status="Active",
        owner="alice", document_name="Standard_Stream", start_date="2026-12-30T10:00:00+00:00",
    )
    terminated = []
    calls = iter([([s1], []), ([], [])])
    monkeypatch.setattr(sessions, "list_active_sessions", lambda cfg: next(calls))
    monkeypatch.setattr(sessions, "prompt_go_back", lambda choices, msg, **kw: "terminate")
    monkeypatch.setattr(
        sessions.questionary, "checkbox", lambda msg, **kw: type("Q", (), {"ask": lambda s: [s1]})()
    )
    monkeypatch.setattr(
        sessions.questionary, "confirm", lambda msg, **kw: type("Q", (), {"ask": lambda s: True})()
    )
    monkeypatch.setattr(
        sessions, "terminate_active_session", lambda p, r, sid: terminated.append((p, r, sid)) or sid
    )

    assert sessions.flow_active_sessions({"profiles": ["dev"], "regions": ["us-east-1"]}) == "menu"
    assert terminated == [("dev", "us-east-1", "sess-1")]
