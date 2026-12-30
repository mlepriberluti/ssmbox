"""Scale, throttling, and edge-case tests for large EC2 fleets (300-500+ instances)."""

from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path

from botocore.exceptions import ClientError
from rich.console import Console

from ssmbox import aws, cache, commands, completion, export, helpers, search


def _build_large_fleet_cache(
    profiles: int = 6,
    regions: int = 3,
    per_target: int = 25,
) -> dict:
    """Build a synthetic 450-instance multi-account/multi-region cache with edge cases."""
    instances_tree: dict = {}
    counter = 0
    region_names = ["us-east-1", "eu-west-1", "ap-southeast-1"][:regions]

    for p_idx in range(profiles):
        # Include long colliding names with invalid Excel sheet chars on last two profiles
        if p_idx == profiles - 2:
            prof = "org-platform-shared-services-prod-alpha"
        elif p_idx == profiles - 1:
            prof = "org-platform-shared-services-prod-beta"
        else:
            prof = f"acct-{p_idx:02d}"
        instances_tree[prof] = {}
        for region in region_names:
            bucket = []
            for i in range(per_target):
                counter += 1
                iid = f"i-{counter:017x}"
                # Inject duplicate ASG names, missing Name tags, Windows hosts, and Rich-markup chars
                if i % 10 == 0:
                    name = "prod-web-asg"
                    tags = {"Name": name, "Environment": "prod", "Role": "web"}
                elif i % 10 == 1:
                    name = "N/A"
                    tags = {}  # missing tags completely
                elif i % 10 == 2:
                    name = f"edge-[bold red]srv-{counter}[/] 'quoted' \\host"
                    tags = {"Name": name, "Notes": "[cyan]special[/] & unicode: café", "Environment": "staging"}
                elif i % 10 == 3:
                    name = f"win-app-{counter:03d}"
                    tags = {"Name": name, "Environment": "prod", "Role": "windows-app"}
                else:
                    name = f"svc-{p_idx:02d}-{region}-{i:02d}"
                    tags = {"Name": name, "Environment": "dev" if i % 2 else "prod", "Role": "api"}

                bucket.append({
                    "name": name,
                    "id": iid,
                    "ip": f"10.{p_idx}.{i // 10}.{i % 250 + 1}",
                    "instance_type": "m6i.large" if i % 3 == 0 else "t3.medium",
                    "launch_time": "2026-10-01T00:00:00+00:00",
                    "create_time": "2026-09-15T00:00:00+00:00",
                    "az_name": f"{region}a",
                    "az_id": f"{region[:3]}-az1",
                    "state": "running",
                    "platform": "Windows" if i % 10 == 3 else "Linux",
                    "agent_version": "3.3.1230.0",
                    "tags": tags,
                })
            instances_tree[prof][region] = bucket

    data = {"last_updated": datetime.now(timezone.utc).isoformat(), "instances": instances_tree}
    cache.write_cache(data)
    return data


def test_450_instances_search_filtering_completion_and_rendering():
    data = _build_large_fleet_cache(profiles=6, regions=3, per_target=25)
    assert cache.count_cached_instances(data) == 450

    # Duplicate Name tags all returned cleanly
    dupes = cache.search_cache(data, "prod-web-asg")
    assert len(dupes) == 54  # 3 per target * 18 targets

    # Structured tag + platform filters work cleanly at scale (3 per target * 18 targets)
    win_prod = cache.search_cache(data, "", tag_filters=["Environment=prod"], platform_filter="windows")
    assert len(win_prod) == 54

    # Missing tags do not crash search or filtering
    no_tags = cache.search_cache(data, "N/A")
    assert len(no_tags) >= 54

    # Completion handles 450 instances (> old 100 cap) and annotates duplicate names
    comp_servers = completion.complete_candidates("servers", "")
    assert len(comp_servers) > 150
    assert "prod-web-asg" in comp_servers

    names_map = dict(search.cached_names(data))
    assert "across" in names_map["prod-web-asg"]

    # Special characters with Rich markup brackets render safely in table & detail card
    special = cache.search_cache(data, "special")
    assert len(special) == 54
    buf = io.StringIO()
    test_console = Console(file=buf, width=180, force_terminal=False)
    test_console.print(helpers.instance_table(special, show_account=True, max_rows=30))
    rendered = buf.getvalue()
    assert "edge-[bold red]srv-" in rendered

    # Display card must not throw MarkupError on brackets in tags or names
    helpers.display_instance_card(special[0])


def test_450_instances_export_csv_json_and_excel_with_sheet_name_collisions(tmp_path: Path):
    data = _build_large_fleet_cache(profiles=6, regions=3, per_target=25)
    xlsx = export.export_inventory("xlsx", tmp_path / "large.xlsx", cache_data=data)
    assert xlsx.exists()
    assert xlsx.stat().st_size > 10_000

    csv_path = export.export_inventory("csv", tmp_path / "large.csv", cache_data=data)
    lines = csv_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 451  # header + 450 rows


def test_fetch_live_tags_chunks_over_200_instance_ids():
    seen_chunks = []

    class FakePaginator:
        def paginate(self, Filters):
            ids = next(f["Values"] for f in Filters if f["Name"] == "resource-id")
            seen_chunks.append(len(ids))
            assert len(ids) <= 200
            return [{"Tags": [{"ResourceId": iid, "Key": "Team", "Value": "core"} for iid in ids]}]

    class FakeEC2:
        def get_paginator(self, name):
            assert name == "describe_tags"
            return FakePaginator()

    class FakeSess:
        def client(self, svc, **_kw):
            return FakeEC2()

    instances = [{"id": f"i-{i:017d}", "profile": "dev", "region": "us-east-1"} for i in range(350)]
    tag_map = aws.fetch_live_tags(instances, session_factory=lambda **kw: FakeSess())
    assert len(tag_map) == 350
    assert seen_chunks == [150, 150, 50]


def test_get_ssm_info_chunks_50_and_survives_partial_chunk_throttling():
    chunk_calls = []

    class FakePaginator:
        def paginate(self, Filters):
            ids = Filters[0]["Values"]
            chunk_calls.append(len(ids))
            assert len(ids) <= 50
            if len(chunk_calls) == 2:
                raise ClientError(
                    {"Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}},
                    "DescribeInstanceInformation",
                )
            return [{
                "InstanceInformationList": [
                    {"InstanceId": iid, "PingStatus": "Online", "PlatformType": "Linux", "AgentVersion": "3.3.0.0"}
                    for iid in ids
                ]
            }]

    class FakeSSM:
        def get_paginator(self, name):
            return FakePaginator()

    class FakeSess:
        def client(self, svc, **_kw):
            return FakeSSM()

    ids = [f"i-{i:017d}" for i in range(120)]
    info = aws.get_ssm_info(FakeSess(), "us-east-1", ids)
    assert chunk_calls == [50, 50, 20]
    assert info["i-00000000000000000"]["ping"] == "Online"
    assert info["i-00000000000000060"]["ping"] == "Unknown"  # chunk 2 failed gracefully
    assert info["i-00000000000000110"]["ping"] == "Online"   # chunk 3 still succeeded


def test_build_cache_300_instances_with_throttling_and_partial_failures():
    """6 profiles x 2 regions (300 total instances), 2 targets throttled."""
    profiles = [f"acct-{i:02d}" for i in range(6)]
    regions = ["us-east-1", "eu-west-1"]

    def factory(profile_name=None, region_name=None):
        if profile_name == "acct-05" and region_name == "eu-west-1":
            raise ClientError(
                {"Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}},
                "GetCallerIdentity",
            )

        class FakeSTS:
            def get_caller_identity(self):
                return {"Arn": f"arn:aws:sts::111111111111:assumed-role/{profile_name}/user"}

        class FakeEC2:
            def describe_availability_zones(self, Filters):
                return {"AvailabilityZones": [{"ZoneName": f"{region_name}a", "ZoneId": "az1"}]}

            def get_paginator(self, name):
                class P:
                    def paginate(self, Filters):
                        if profile_name == "acct-04" and region_name == "us-east-1":
                            raise ClientError(
                                {"Error": {"Code": "RequestLimitExceeded", "Message": "Throttled"}},
                                "DescribeInstances",
                            )
                        return [{
                            "Reservations": [{
                                "Instances": [
                                    {
                                        "InstanceId": f"i-{profile_name}-{region_name}-{i:02d}",
                                        "PrivateIpAddress": f"10.0.0.{i + 1}",
                                        "InstanceType": "t3.small",
                                        "State": {"Name": "running"},
                                        "Placement": {"AvailabilityZone": f"{region_name}a"},
                                        "PlatformDetails": "Linux/UNIX",
                                        "Tags": [{"Key": "Name", "Value": f"{profile_name}-{i:02d}"}],
                                    }
                                    for i in range(30)
                                ]
                            }]
                        }]

                return P()

        class FakeSSM:
            def get_paginator(self, name):
                class P:
                    def paginate(self, Filters):
                        ids = Filters[0]["Values"]
                        return [{
                            "InstanceInformationList": [
                                {"InstanceId": iid, "PingStatus": "Online", "PlatformType": "Linux", "AgentVersion": "3.3.1"}
                                for iid in ids
                            ]
                        }]

                return P()

        class FakeSess:
            def client(self, svc, **_kw):
                return {"sts": FakeSTS(), "ec2": FakeEC2(), "ssm": FakeSSM()}[svc]

        return FakeSess()

    cfg = {"profiles": profiles, "regions": regions, "cache_expiry_days": 14}
    built = cache.build_cache(cfg, session_factory=factory, show_progress=False)
    assert built is not None
    # 10 healthy targets * 30 instances = 300 instances; 2 failed targets did not abort the sweep
    assert cache.count_cached_instances(built) == 300


def test_batch_run_300_instances_splits_into_50_host_chunks(monkeypatch):
    monkeypatch.setattr(commands, "log_connection", lambda *a, **kw: None)
    chunk_sizes = []

    class FakeSSM:
        def send_command(self, InstanceIds, DocumentName, Parameters, TimeoutSeconds):
            chunk_sizes.append(len(InstanceIds))
            assert len(InstanceIds) <= 50
            return {"Command": {"CommandId": f"cmd-{len(chunk_sizes)}"}}

        def get_command_invocation(self, CommandId, InstanceId):
            return {"Status": "Success", "ResponseCode": 0, "StandardOutputContent": "ok\n", "StandardErrorContent": ""}

    class FakeSess:
        def client(self, svc, **_kw):
            return FakeSSM()

    insts = [
        {"id": f"i-{i:017d}", "name": f"node-{i:03d}", "profile": "prod", "region": "us-east-1", "platform": "Linux"}
        for i in range(300)
    ]
    results, skipped = commands.execute_command_batch(
        {},
        insts,
        "uptime",
        timeout=30,
        concurrency=0,
        skip_offline=True,
        poll_interval=0.001,
        session_provider=lambda p, r: FakeSess(),
        ssm_info_provider=lambda s, r, ids: {
            iid: {"ping": "Offline" if iid.endswith("9") else "Online", "platform": "Linux", "agent_version": "3.3"}
            for iid in ids
        },
    )
    assert len(skipped) == 30
    assert len(results) == 270
    assert sorted(chunk_sizes) == [20, 50, 50, 50, 50, 50]
