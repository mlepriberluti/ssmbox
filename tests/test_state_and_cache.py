"""Cache build, TTL/invalidation, partial failures, and memoization tests."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from ssmbox import cache, paths


def test_live_merge_does_not_make_stale_cache_look_fresh(sample_cache, instance):
    cache.add_instances_to_cache([
        {**instance("new", "i-new"), "profile": "dev", "region": "us-east-1", "ssm_ping": "Online"}
    ])
    data = cache.load_cache()
    assert data is not None
    assert data["last_updated"] == "2026-10-01T00:00:00+00:00"
    assert not cache.is_cache_valid({"cache_expiry_days": 14})
    stored = [i for i in data["instances"]["dev"]["us-east-1"] if i["id"] == "i-new"][0]
    assert "ssm_ping" not in stored
    assert "profile" not in stored
    assert "region" not in stored


def test_live_merge_updates_existing_entry(sample_cache):
    cache.add_instances_to_cache([
        {"id": "i-0000000000000002", "ip": "10.9.9.9", "profile": "dev", "region": "us-east-1"}
    ])
    data = cache.load_cache()
    assert data is not None
    entries = [i for i in data["instances"]["dev"]["us-east-1"] if i["id"] == "i-0000000000000002"]
    assert len(entries) == 1
    assert entries[0]["ip"] == "10.9.9.9"


def test_live_merge_without_cache_marks_it_never_built(instance):
    cache.add_instances_to_cache([{**instance("x", "i-x"), "profile": "p", "region": "r"}])
    data = cache.load_cache()
    assert data is not None
    assert data["last_updated"] is None
    assert cache.get_cache_age_string() == "never fully built"


def test_load_cache_picks_up_external_changes(sample_cache):
    assert cache.load_cache() is cache.load_cache()
    paths.cache_file().write_text(json.dumps({"last_updated": None, "instances": {"x": {}}}), encoding="utf-8")
    data = cache.load_cache()
    assert data is not None
    assert data["instances"] == {"x": {}}


def test_cache_ttl_fresh_vs_expired_and_clear(instance):
    recent = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    cache.write_cache({"last_updated": recent, "instances": {"dev": {"us-east-1": [instance("a", "i-1")]}}})
    assert cache.is_cache_valid({"cache_expiry_days": 14}) is True
    assert cache.count_cached_instances(cache.load_cache()) == 1

    old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    cache.write_cache({"last_updated": old, "instances": {"dev": {"us-east-1": [instance("a", "i-1")]}}})
    assert cache.is_cache_valid({"cache_expiry_days": 14}) is False

    assert cache.clear_cache() is True
    assert cache.load_cache() is None
    assert cache.clear_cache() is False


def test_cache_age_strings_and_platform_upgrade_detection(instance):
    assert cache.get_cache_age_string() == "no cache"
    for delta, expected in (
        (timedelta(seconds=10), "just now"),
        (timedelta(minutes=5), "5m ago"),
        (timedelta(hours=3), "3h ago"),
        (timedelta(days=4), "4d ago"),
    ):
        ts = (datetime.now(timezone.utc) - delta).isoformat()
        cache.write_cache({"last_updated": ts, "instances": {"dev": {"us-east-1": [instance("a", "i-1")]}}})
        assert cache.get_cache_age_string() == expected

    assert cache.cache_needs_platform_upgrade({"instances": {"dev": {"us-east-1": [{"id": "i-1"}]}}}) is True
    assert cache.cache_needs_platform_upgrade({"instances": {"dev": {"us-east-1": [{"id": "i-1", "platform": ""}]}}}) is True
    assert cache.cache_needs_platform_upgrade({"instances": {"dev": {"us-east-1": [{"id": "i-1", "platform": "Linux"}]}}}) is False


def test_build_cache_preserves_previous_on_partial_failure_and_keeps_stale_if_all_fail(sample_cache):
    def fake_factory(profile_name=None, region_name=None):
        if profile_name == "staging":
            raise RuntimeError("throttled")

        class FakeSTS:
            def get_caller_identity(self):
                return {"Arn": "arn:aws:sts::111111111111:assumed-role/Dev/user"}

        class FakeEC2:
            def describe_availability_zones(self, Filters):
                return {"AvailabilityZones": [{"ZoneName": "us-east-1a", "ZoneId": "use1-az1"}]}

            def get_paginator(self, name):
                class P:
                    def paginate(self, Filters):
                        return [{
                            "Reservations": [{
                                "Instances": [{
                                    "InstanceId": "i-fresh-1",
                                    "PrivateIpAddress": "10.0.5.1",
                                    "InstanceType": "t3.micro",
                                    "State": {"Name": "running"},
                                    "Placement": {"AvailabilityZone": "us-east-1a"},
                                    "PlatformDetails": "Linux/UNIX",
                                    "Tags": [{"Key": "Name", "Value": "fresh-web-01"}],
                                }]
                            }]
                        }]

                return P()

        class FakeSSM:
            def get_paginator(self, name):
                class P:
                    def paginate(self, Filters):
                        return [{
                            "InstanceInformationList": [{
                                "InstanceId": "i-fresh-1",
                                "PingStatus": "Online",
                                "PlatformType": "Linux",
                                "AgentVersion": "3.3.1000.0",
                            }]
                        }]

                return P()

        class FakeSess:
            def client(self, svc, **_kw):
                return {"sts": FakeSTS(), "ec2": FakeEC2(), "ssm": FakeSSM()}[svc]

        return FakeSess()

    cfg = {"profiles": ["dev", "staging"], "regions": ["us-east-1", "eu-west-1"], "cache_expiry_days": 14}
    built = cache.build_cache(cfg, session_factory=fake_factory, show_progress=False)
    assert built is not None
    # dev succeeded with fresh instance; staging/eu-west-1 failed and preserved previous entry!
    assert [i["id"] for i in built["instances"]["dev"]["us-east-1"]] == ["i-fresh-1"]
    assert [i["id"] for i in built["instances"]["staging"]["eu-west-1"]] == ["i-0000000000000005"]
    assert cache.is_cache_valid(cfg) is True

    # If ALL targets fail, last_updated must NOT be bumped to now.
    old_ts = "2025-01-01T00:00:00+00:00"
    cache.write_cache({"last_updated": old_ts, "instances": built["instances"]})

    def all_fail(profile_name=None, region_name=None):
        raise RuntimeError("offline")

    built_fail = cache.build_cache(cfg, session_factory=all_fail, show_progress=False)
    assert built_fail is not None
    assert built_fail["last_updated"] == old_ts
    assert cache.is_cache_valid(cfg) is False
